"""Retired execution entry, retained only to explain the explicit migration."""

MIGRATION_MESSAGE = (
    "qualify-clean was retired: use robotactile-next supervise --config PLAN "
    "[--runtime RUNTIME]. Build an explicit Clean engineering plan with "
    "robotactile.planning.build_clean_supervised_plan; share node_state per node. "
    "Old launch configs are not converted implicitly (cohort/budgets/ownership "
    "must be explicit). Existing results remain readable with qualification-report."
)


def main() -> int:
    raise SystemExit(MIGRATION_MESSAGE)


if __name__ == "__main__":
    main()
