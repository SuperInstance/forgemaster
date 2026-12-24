"""Executable Forgemaster example; install the package before running this file."""

from forgemaster import Artifact, Forge, ForgeConfig, Recipe, Step


def main() -> None:
    """Build a small dependency graph through the public Forge API."""
    completed_in_order = []

    def action(name):
        def run():
            completed_in_order.append(name)
            return True

        return run

    recipe = Recipe(
        name="build-skiff",
        tags=["demo"],
        steps=[
            Step("cut-wood", action("cut-wood")),
            Step("forge-nails", action("forge-nails")),
            Step(
                "assemble-hull",
                action("assemble-hull"),
                depends_on=["cut-wood", "forge-nails"],
            ),
            Step("waterproof-seams", action("waterproof-seams"), depends_on=["assemble-hull"]),
            Step("sea-trial", action("sea-trial"), depends_on=["waterproof-seams"]),
        ],
        # Metadata is fingerprinted, not enforced as a resource limit.
        constraint_profile={"max_memory_mb": 128},
    )

    forge = Forge(ForgeConfig(retry_default=1))
    ticket = forge.submit(recipe, submitted_by="quick-start")
    result = forge.build_one()
    if not result["success"]:
        raise RuntimeError(f"Demo build failed: {result['errors']}")

    artifact = Artifact(
        name="skiff-plan",
        path="build/skiff-plan.txt",
        recipe_name=recipe.name,
        tags=["demo"],
    )
    artifact.compute_digest(b"Forgemaster quick-start skiff plan\n")
    forge.register_artifact(artifact)

    print(f"Ticket: {ticket}")
    print(f"Executed in dependency order: {completed_in_order}")
    print(f"Completed steps: {result['completed_steps']}")
    print(f"Elapsed: {result['build_time_ms']} ms")
    print(f"Recipe fingerprint: {recipe.fingerprint()}")
    print(f"Artifact SHA-256: {artifact.digest}")
    print(f"Monitor summary: {forge.monitor.summary(recipe.name)}")


if __name__ == "__main__":
    main()
