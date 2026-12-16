"""Prepare a UniVTAC ACT task and run its first paired group unless --full is requested."""

import argparse
import os
import subprocess
import sys
from pathlib import Path
from zipfile import BadZipFile

import prepare_act
import prepare_assets


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=sorted(prepare_assets.PORTABLE["protocols"]),
                        default=prepare_act.DEFAULT_TASK, help="Task ID (default: %(default)s)")
    parser.add_argument("--weights", type=Path, help="Use an existing ACT root without downloading weights")
    parser.add_argument("--source", help="Alternative task bundle directory, ZIP or HTTPS ZIP URL")
    parser.add_argument("--no-open", action="store_true", help="Save the HTML report without opening it")
    parser.add_argument("--record", action="store_true",
                        help="Save a replay of the first seed group, even with --full (requires Pillow)")
    parser.add_argument("--output", type=Path, help="New results folder (default: automatic)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-only", action="store_true", help="Prepare inputs without starting Isaac Sim")
    mode.add_argument("--full", action="store_true", help="Evaluate all 100 starting states (1,500 episodes)")
    args = parser.parse_args()
    if not os.environ.get("UNIVTAC_ROOT"):
        parser.error("Set UNIVTAC_ROOT first. See examples/real_task/README.md.")
    root = Path(os.environ["UNIVTAC_ROOT"]).expanduser().absolute()
    task = args.task
    try:
        prepare_assets.prepare(task, location=args.source)
        config = prepare_act.prepare(
            args.weights or Path(".robotouch/weights/act"), root, Path(".robotouch/act") / task,
            fetch=args.weights is None, task=task,
        )
    except subprocess.SubprocessError:
        parser.error("Cannot read the UniVTAC Git checkout. Check UNIVTAC_ROOT and its origin.")
    except (BadZipFile, OSError, ValueError, KeyError, RuntimeError) as error:
        parser.error(str(error))
    print(f"ACT ready: {config}", flush=True)
    if args.prepare_only:
        return

    # Delegate to the same single-file CLI used for a custom policy.
    os.environ["UNIVTAC_ROOT"] = str(root)
    os.environ["ROBOTOUCH_ACT_CONFIG"] = str(config)
    adapter = Path(__file__).resolve().parents[1] / "examples/real_task/act_univtac.py"
    command = [sys.executable, "-m", "robotouch.cli", "evaluate",
               "--model", str(adapter), "--assets", str(Path("assets") / task)]
    if not args.full:
        command.append("--first-group")
    if args.no_open:
        command.append("--no-open")
    if args.record:
        command.append("--record")
    if args.output:
        command.extend(["--output", str(args.output)])
    os.execv(sys.executable, command)


if __name__ == "__main__":
    main()
