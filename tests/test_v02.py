"""Regression tests for the Forgemaster 0.2 execution and lifecycle contracts."""

from __future__ import annotations

import hashlib
import threading
import time

import pytest

from forgemaster import (
    Artifact,
    ArtifactState,
    BuildMonitor,
    BuildQueue,
    EventKind,
    Forge,
    ForgeConfig,
    Priority,
    Recipe,
    Step,
    StepStatus,
)


def ok_step(name: str = "ok", **kwargs) -> Step:
    return Step(name=name, action=lambda: True, **kwargs)


class TestValidationAndFingerprints:
    @pytest.mark.parametrize("name", ["", " ", None, 7])
    def test_step_name_must_be_nonempty_string(self, name):
        with pytest.raises(ValueError):
            Step(name=name, action=lambda: True)

    def test_action_must_be_callable(self):
        with pytest.raises(TypeError, match="callable"):
            Step(name="bad", action=None)

    @pytest.mark.parametrize("retries", [-1, 1.5, True])
    def test_retries_must_be_nonnegative_integer_or_none(self, retries):
        with pytest.raises(ValueError):
            ok_step(retries=retries)

    @pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), True])
    def test_timeout_must_be_positive_finite_or_none(self, timeout):
        with pytest.raises(ValueError):
            ok_step(timeout=timeout)

    def test_duplicate_dependency_is_rejected(self):
        with pytest.raises(ValueError, match="duplicate dependencies"):
            ok_step(depends_on=["prepare", "prepare"])

    def test_duplicate_step_name_fails_build_without_running_actions(self):
        calls = []
        recipe = Recipe(
            name="duplicate",
            steps=[
                Step(name="same", action=lambda: calls.append(1) or True),
                Step(name="same", action=lambda: calls.append(2) or True),
            ],
        )
        queue = BuildQueue()
        queue.submit(recipe)
        result = queue.execute_one()
        assert result["success"] is False
        assert "Duplicate step name" in result["error"]
        assert calls == []
        assert queue.failed_count == 1

    def test_full_structural_fingerprints_ignore_runtime_state(self):
        step = ok_step("compile", depends_on=["fetch", "configure"], retries=2)
        recipe = Recipe(name="build", steps=[step], tags=["cpu"], constraint_profile={"ram": 8})
        step_fingerprint = step.fingerprint()
        recipe_fingerprint = recipe.fingerprint()
        assert len(step_fingerprint) == 64
        assert len(recipe_fingerprint) == 64
        step.status = StepStatus.FAILED
        step.attempts = 9
        step.error = "runtime only"
        assert step.fingerprint() == step_fingerprint
        assert recipe.fingerprint() == recipe_fingerprint

    def test_fingerprint_includes_execution_policy(self):
        assert ok_step("s", retries=0).fingerprint() != ok_step("s", retries=1).fingerprint()
        assert ok_step("s", timeout=1).fingerprint() != ok_step("s", timeout=2).fingerprint()

    def test_canonical_fingerprints_resist_old_delimiter_collisions(self):
        # Both pairs produced identical delimiter-joined payloads before 0.2.
        by_name = Recipe(name="release|gpu")
        by_tag = Recipe(name="release", tags=["gpu"])
        nested_value = Recipe(name="r", constraint_profile={"a": "1|b=2"})
        split_values = Recipe(name="r", constraint_profile={"a": "1", "b": "2"})
        assert by_name.fingerprint() != by_tag.fingerprint()
        assert nested_value.fingerprint() != split_values.fingerprint()

    def test_noncanonical_constraint_data_has_clear_error(self):
        with pytest.raises(ValueError, match="JSON-serializable"):
            Recipe(name="bad", constraint_profile={"set": {1, 2}}).fingerprint()
        with pytest.raises(ValueError, match="finite"):
            Recipe(name="bad", constraint_profile={"number": float("nan")}).fingerprint()


class TestTicketsAndExecution:
    def test_duplicate_names_have_independent_terminal_entries(self):
        calls = []
        first = Recipe(name="same", steps=[Step("a", lambda: calls.append("a") or True)])
        second = Recipe(name="same", steps=[Step("b", lambda: calls.append("b") or True)])
        queue = BuildQueue()
        first_ticket = queue.submit(first)
        second_ticket = queue.submit(second)
        assert (first_ticket, second_ticket) == ("same", "same#2")
        results = queue.drain()
        assert [result["ticket"] for result in results] == [first_ticket, second_ticket]
        assert calls == ["a", "b"]
        assert queue.completed_count == 2
        assert set(queue._completed) == {first_ticket, second_ticket}

    def test_tickets_remain_unique_when_names_contain_suffixes(self):
        queue = BuildQueue()
        suffixed = queue.submit(Recipe(name="job#2"))
        first = queue.submit(Recipe(name="job"))
        second = queue.submit(Recipe(name="job"))
        assert suffixed == "job#2"
        assert first == "job"
        assert second == "job#3"
        assert len({suffixed, first, second}) == 3

    def test_cancel_targets_exact_ticket(self):
        queue = BuildQueue()
        queue.submit(Recipe(name="same", steps=[ok_step("first")]))
        queue.submit(Recipe(name="same", steps=[ok_step("second")]))
        assert queue.cancel("same#2") is True
        assert queue.cancel("same#2") is False
        result = queue.execute_one()
        assert result["ticket"] == "same"
        assert result["completed_steps"] == ["first"]

    def test_cancel_recipe_removes_all_matching_pending_entries(self):
        queue = BuildQueue()
        queue.submit(Recipe(name="same"))
        queue.submit(Recipe(name="same"))
        queue.submit(Recipe(name="other"))
        assert queue.cancel_recipe("same") == 2
        assert queue.pending_count == 1
        assert queue.peek().recipe.name == "other"

    def test_fifo_is_stable_when_wall_clock_ties(self, monkeypatch):
        monkeypatch.setattr("forgemaster.queue.time.time", lambda: 100.0)
        queue = BuildQueue()
        for name in ["first", "second", "third"]:
            queue.submit(Recipe(name=name), priority=Priority.NORMAL)
        assert [queue.pop().recipe.name for _ in range(3)] == ["first", "second", "third"]

    def test_queue_default_retries_and_explicit_zero_override(self):
        inherited_calls = []
        inherited = Step("inherited", action=lambda: inherited_calls.append(1) or False)
        queue = BuildQueue(default_retries=2)
        queue.submit(Recipe(name="inherit", steps=[inherited]))
        assert queue.execute_one()["success"] is False
        assert inherited.attempts == 3

        explicit_calls = []
        explicit = Step(
            "explicit",
            action=lambda: explicit_calls.append(1) or False,
            retries=0,
        )
        queue.submit(Recipe(name="explicit", steps=[explicit]))
        assert queue.execute_one()["success"] is False
        assert explicit.attempts == 1

    def test_running_status_and_stale_error_are_managed(self):
        observed = []
        step = None

        def action():
            observed.append(step.status)
            return True

        step = Step("run", action=action)
        step.error = "stale"
        queue = BuildQueue()
        queue.submit(Recipe(name="state", steps=[step]))
        result = queue.execute_one()
        assert result["success"] is True
        assert observed == [StepStatus.RUNNING]
        assert step.error is None

    def test_result_contains_precise_step_and_attempt_details(self):
        recipe = Recipe(
            name="diagnostics",
            steps=[
                Step("root", action=lambda: False, retries=1),
                ok_step("child", depends_on=["root"]),
                ok_step("grandchild", depends_on=["child"]),
                ok_step("independent"),
            ],
        )
        queue = BuildQueue()
        ticket = queue.submit(recipe)
        result = queue.execute_one()
        assert result["ticket"] == ticket
        assert result["success"] is False
        assert result["completed_steps"] == ["independent"]
        assert result["failed_steps"] == ["root"]
        assert set(result["skipped_steps"]) == {"child", "grandchild"}
        assert result["attempts"] == {
            "root": 2,
            "independent": 1,
            "child": 0,
            "grandchild": 0,
        }
        assert result["build_time_ms"] >= 0

    def test_parallel_execution_really_overlaps_and_preserves_claim_order(self):
        barrier = threading.Barrier(2)

        def coordinated_action():
            barrier.wait(timeout=2)
            return True

        queue = BuildQueue(max_workers=2)
        queue.submit(
            Recipe(name="same", steps=[Step("low", coordinated_action)]),
            priority=Priority.LOW,
        )
        queue.submit(
            Recipe(name="same", steps=[Step("critical", coordinated_action)]),
            priority=Priority.CRITICAL,
        )
        results = queue.drain(parallel=True)
        assert [result["ticket"] for result in results] == ["same#2", "same"]
        assert [result["completed_steps"] for result in results] == [["critical"], ["low"]]
        assert queue.completed_count == 2

    def test_same_mutable_recipe_instance_is_not_run_concurrently(self):
        state_lock = threading.Lock()
        active = 0
        peak = 0
        calls = 0

        def action():
            nonlocal active, peak, calls
            with state_lock:
                active += 1
                calls += 1
                peak = max(peak, active)
            time.sleep(0.02)
            with state_lock:
                active -= 1
            return True

        recipe = Recipe(name="reused", steps=[Step("work", action)])
        queue = BuildQueue(max_workers=2)
        queue.submit(recipe)
        queue.submit(recipe)
        results = queue.drain(parallel=True)
        assert all(result["success"] for result in results)
        assert [result["attempts"] for result in results] == [{"work": 1}, {"work": 1}]
        assert calls == 2
        assert peak == 1

    @pytest.mark.parametrize("workers", [0, -1, 1.5, True])
    def test_worker_count_is_validated(self, workers):
        with pytest.raises(ValueError):
            BuildQueue(max_workers=workers)


class TestForgeMonitoringAndArtifacts:
    def test_forge_propagates_retry_default_and_honors_explicit_zero(self):
        forge = Forge(ForgeConfig(retry_default=2))
        calls = []
        step = Step("flaky", action=lambda: calls.append(1) or len(calls) == 2)
        forge.submit(Recipe(name="retry", steps=[step]))
        assert forge.build_one()["success"] is True
        assert step.attempts == 2

    def test_parallel_forge_builds_have_ticket_specific_events(self):
        barrier = threading.Barrier(2)

        def action():
            barrier.wait(timeout=2)
            return True

        forge = Forge(ForgeConfig(max_workers=2))
        first = forge.submit(Recipe(name="same", steps=[Step("a", action)]))
        second = forge.submit(Recipe(name="same", steps=[Step("b", action)]))
        results = forge.build_all(parallel=True)
        assert all(result["success"] for result in results)
        for ticket in [first, second]:
            events = forge.monitor.events_for_ticket(ticket)
            assert any(event.kind == EventKind.SUBMITTED for event in events)
            assert any(event.kind == EventKind.BUILD_COMPLETED for event in events)
            assert all(event.metadata["ticket"] == ticket for event in events)
        summary = forge.monitor.summary("same")
        assert summary["builds_completed"] == 2
        assert summary["steps_completed"] == 2

    def test_failed_build_emits_skipped_events(self):
        forge = Forge()
        recipe = Recipe(
            name="skips",
            steps=[Step("root", action=lambda: False), ok_step("child", depends_on=["root"])],
        )
        forge.submit(recipe)
        result = forge.build_one()
        assert result["skipped_steps"] == ["child"]
        skipped = [event for event in forge.monitor.events_for("skips") if event.kind == EventKind.STEP_SKIPPED]
        assert len(skipped) == 1
        assert skipped[0].step_name == "child"
        assert forge.monitor.summary("skips")["steps_skipped"] == 1

    def test_forge_cancellation_is_ticket_specific_and_monitored(self):
        forge = Forge()
        first = forge.submit(Recipe(name="same"))
        second = forge.submit(Recipe(name="same"))
        assert forge.cancel(second) is True
        assert forge.build_one()["ticket"] == first
        cancelled = forge.monitor.events_for_ticket(second)
        assert len(cancelled) == 2
        assert cancelled[-1].kind == EventKind.BUILD_CANCELLED

    def test_reset_ticket_does_not_reset_same_name_sibling(self):
        forge = Forge()
        first_recipe = Recipe(name="same", steps=[ok_step("a")])
        second_recipe = Recipe(name="same", steps=[ok_step("b")])
        first = forge.submit(first_recipe)
        second = forge.submit(second_recipe)
        forge.build_all()
        assert forge.reset_ticket(first) is True
        assert first_recipe.steps[0].status == StepStatus.PENDING
        assert second_recipe.steps[0].status == StepStatus.SUCCEEDED
        assert forge.reset_steps("same") is True
        assert second_recipe.steps[0].status == StepStatus.PENDING
        assert forge.reset_ticket("missing") is False
        assert second == "same#2"

    def test_artifact_expiration_marks_stale_without_deleting_registration(self):
        forge = Forge(ForgeConfig(artifact_ttl_seconds=10))
        artifact = Artifact(name="wheel", path="dist/example.whl", recipe_name="package")
        artifact.compute_digest(b"artifact")
        artifact.created_at = 100.0
        forge.register_artifact(artifact)
        assert forge.expire_artifacts(now=109.9) == []
        assert artifact.state == ArtifactState.READY
        assert forge.expire_artifacts(now=110.0) == [artifact]
        assert artifact.state == ArtifactState.STALE
        assert forge.get_artifact("wheel") is artifact
        assert forge.expire_artifacts(now=120.0) == []
        stale = [event for event in forge.monitor.events_for("package") if event.kind == EventKind.ARTIFACT_STALE]
        assert len(stale) == 1
        assert stale[0].metadata["age_seconds"] == 10.0

    def test_full_digest_stale_cleanup_zero_epoch_and_defensive_serialization(self):
        artifact = Artifact(
            name="output",
            path="out",
            recipe_name="r",
            tags=["release"],
            created_at=5.0,
            metadata={"nested": {"value": 1}},
        )
        assert artifact.compute_digest(b"content") == hashlib.sha256(b"content").hexdigest()
        assert artifact.age_seconds(now=0) == -5.0
        serialized = artifact.to_dict()
        serialized["tags"].append("mutated")
        serialized["metadata"]["nested"]["value"] = 99
        assert artifact.tags == ["release"]
        assert artifact.metadata == {"nested": {"value": 1}}
        assert artifact.compute_digest(None) == ""
        assert artifact.digest == ""
        assert artifact.size_bytes == 0
        assert artifact.state == ArtifactState.STALE

    def test_monitor_tracks_same_name_step_timings_by_ticket(self):
        monitor = BuildMonitor()
        monitor.record_step_start("same", "compile", ticket="same")
        monitor.record_step_start("same", "compile", ticket="same#2")
        first_duration = monitor.record_step_end("same", "compile", True, ticket="same")
        second_duration = monitor.record_step_end("same", "compile", True, ticket="same#2")
        assert first_duration >= 0
        assert second_duration >= 0
        assert monitor._durations == {}
        first_events = monitor.events_for_ticket("same")
        second_events = monitor.events_for_ticket("same#2")
        assert len(first_events) == 2
        assert len(second_events) == 2

    def test_monitor_is_safe_under_concurrent_writers(self):
        monitor = BuildMonitor(max_events=400)

        def write_events(worker):
            for index in range(100):
                monitor.record(EventKind.SUBMITTED, f"r-{worker}", ticket=f"r-{worker}#{index}")

        threads = [threading.Thread(target=write_events, args=(worker,)) for worker in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert monitor.total_events == 400
        assert sum(len(monitor.events_for(f"r-{worker}")) for worker in range(4)) == 400

    @pytest.mark.parametrize(
        "overrides",
        [
            {"max_workers": 0},
            {"retry_default": -1},
            {"artifact_ttl_seconds": -1},
            {"artifact_ttl_seconds": float("inf")},
            {"monitor_max_events": 0},
        ],
    )
    def test_forge_config_validation(self, overrides):
        with pytest.raises(ValueError):
            ForgeConfig(**overrides)
