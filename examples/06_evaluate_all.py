"""Run Clean, 14 faults and report export with the CPU demo or your own task module."""

import argparse
from importlib import import_module
from pathlib import Path

from robotouch import evaluate_all
from robotouch.sdk.demo import evaluate_demo


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument(
        "--tasks", metavar="MODULE",
        help="Trusted, installed Python module with build_tasks(). Omit for the CPU demo.",
    )
    args = parser.parse_args()
    if args.tasks is None:
        summary = evaluate_demo(output_dir=args.output)
    else:
        # Only an explicit developer-supplied module can provide executable adapters.
        # Invalid bindings fail here. Never substitute demo data for a real task.
        tasks = import_module(args.tasks).build_tasks()
        summary = evaluate_all(tasks, output_dir=args.output)
    coverage = summary["coverage"]
    print(f"{summary['mode']} | condition rows: {coverage['rows']}")
    print(f"Complete groups: {coverage['included_groups']}/{coverage['groups']}")
    print("Open", (args.output / "report.html").resolve())


if __name__ == "__main__":
    main()
