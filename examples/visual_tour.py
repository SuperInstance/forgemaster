"""Runnable scenarios shown in docs/PYTHON-CORE-VISUAL-GUIDE.md."""

from __future__ import annotations

import json
import threading

from forgemaster import EventKind, Forge, ForgeConfig, Priority, Recipe, Step


def dependency_and_retry() -> dict[str, object]:
    """Run a release graph with one inherited retry and an independent branch."""
    attempts = {"fetch": 0}

    def fetch_source() -> bool:
        attempts["fetch"] += 1
        return attempts["fetch"] >= 2

    forge = Forge(ForgeConfig(retry_default=1))
    recipe = Recipe(
        name="release",
        steps=[
            Step("fetch", fetch_source),
            Step("compile", lambda: True, depends_on=["fetch"]),
            Step("test", lambda: True, depends_on=["compile"]),
            Step("package", lambda: True, depends_on=["test"]),
            Step("lint", lambda: True, depends_on=["fetch"]),
        ],
    )
    ticket = forge.submit(recipe, submitted_by="visual-tour")
    result = forge.build_one()

    assert result["success"] is True
    assert result["completed_steps"] == ["compile", "fetch", "lint", "package", "test"]
    assert result["attempts"] == {
        "fetch": 2,
        "compile": 1,
        "test": 1,
        "package": 1,
        "lint": 1,
    }
    events = forge.monitor.events_for_ticket(ticket)
    assert any(event.kind == EventKind.BUILD_COMPLETED for event in events)

    return {
        "scenario": "dependency order and retry",
        "ticket": ticket,
        "completed_steps": result["completed_steps"],
        "attempts": result["attempts"],
        "ticket_events": len(events),
    }


def failure_and_independent_work() -> dict[str, object]:
    """Show that failure skips descendants without blocking an independent branch."""
    calls: list[str] = []

    def record(name: str, outcome: bool = True):
        def action() -> bool:
            calls.append(name)
            return outcome

        return action

    recipe = Recipe(
        name="failure-tour",
        steps=[
            Step("prepare", record("prepare")),
            Step("migrate", record("migrate", outcome=False), retries=2),
            Step("schema check", record("schema check"), depends_on=["migrate"]),
            Step("serve", record("serve"), depends_on=["schema check"]),
            Step("audit", record("audit"), depends_on=["prepare"]),
        ],
    )
    forge = Forge()
    ticket = forge.submit(recipe)
    result = forge.build_one()

    assert result["success"] is False
    assert result["completed_steps"] == ["audit", "prepare"]
    assert result["failed_steps"] == ["migrate"]
    assert result["skipped_steps"] == ["schema check", "serve"]
    assert result["attempts"]["migrate"] == 3
    assert calls == ["prepare", "migrate", "migrate", "migrate", "audit"]
    assert result["attempts"]["schema check"] == 0
    assert result["attempts"]["serve"] == 0

    return {
        "scenario": "failure and independent work",
        "ticket": ticket,
        "completed_steps": result["completed_steps"],
        "failed_steps": result["failed_steps"],
        "skipped_steps": result["skipped_steps"],
        "attempts": result["attempts"],
    }


def parallel_claim_order() -> dict[str, object]:
    """Overlap two recipes while retaining priority claim order in the result list."""
    barrier = threading.Barrier(2)

    def coordinated_action() -> bool:
        # Both actions must reach this barrier; sequential execution would time out.
        barrier.wait(timeout=2)
        return True

    forge = Forge(ForgeConfig(max_workers=2))
    low = forge.submit(
        Recipe("report", [Step("render-low", coordinated_action)]),
        Priority.LOW,
    )
    high = forge.submit(
        Recipe("report", [Step("render-high", coordinated_action)]),
        Priority.HIGH,
    )
    results = forge.build_all(parallel=True)

    assert [result["ticket"] for result in results] == [high, low]
    assert all(result["success"] for result in results)
    for ticket, step_name in [(high, "render-high"), (low, "render-low")]:
        events = forge.monitor.events_for_ticket(ticket)
        assert any(event.kind == EventKind.SUBMITTED for event in events)
        assert any(event.kind == EventKind.BUILD_COMPLETED for event in events)
        assert any(event.step_name == step_name for event in events)

    return {
        "scenario": "parallel execution and claim order",
        "submitted_first": low,
        "submitted_second": high,
        "returned_ticket_order": [result["ticket"] for result in results],
        "completed_steps": [result["completed_steps"] for result in results],
    }


def main() -> None:
    """Run and print every scenario used by the visual guide."""
    scenarios = [
        dependency_and_retry(),
        failure_and_independent_work(),
        parallel_claim_order(),
    ]
    for scenario in scenarios:
        print(json.dumps(scenario, indent=2))


if __name__ == "__main__":
    main()
