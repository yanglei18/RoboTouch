"""Local SDK commands. Keep optional model and YAML imports off the help path."""

from __future__ import annotations

import json
import os
import sys
from contextlib import AbstractContextManager, nullcontext
from importlib import import_module
from pathlib import Path
from time import monotonic
from uuid import uuid4


def add_arguments(commands):
    def command(name, help_text):
        parser = commands.add_parser(name, help=help_text, description=help_text)
        parser.set_defaults(local_action=True)
        return parser

    command("list-faults", "List all tactile faults and dimensions")
    preview = command("visualize", "Write an offline synthetic tactile preview")
    preview.add_argument("--fault", required=True, help="Short code such as F4")
    preview.add_argument("--output", type=Path, help="Fresh HTML file")
    assets = command("check-assets", "Read the task protocol and rest bundle only")
    assets.add_argument("--task", required=True)
    assets.add_argument("--assets", type=Path, help="Defaults to assets/TASK")
    evaluate = command("evaluate", "Run one local suite and export matched results")
    source = evaluate.add_mutually_exclusive_group(required=True)
    source.add_argument("--model", type=Path, metavar="FILE",
                        help="Trusted Python file defining MyPolicy.predict or make_policy(scope)")
    source.add_argument("--demo", action="store_true", help="Synthetic CPU contact example")
    source.add_argument("--factory", help="Trusted installed module:factory returning a Benchmark")
    source.add_argument("--config", type=Path, help="Trusted local JSON or YAML job file")
    evaluate.add_argument("--task", help="Override TASK in --model FILE, e.g. lift_can")
    evaluate.add_argument("--first-group", action="store_true",
                          help="Check one real task with --model using its first seed and all 15 conditions")
    evaluate.add_argument("--assets", type=Path, help="Task folder for --model (default: ROBOTOUCH_ASSETS or assets/TASK)")
    evaluate.add_argument("--output", type=Path, help="Fresh directory (automatic for --model), or the original for --resume")
    evaluate.add_argument("--run-id", help="Stable digest of your external inputs for checkpointing")
    evaluate.add_argument("--resume", action="store_true", help="Continue matching unfinished progress")
    evaluate.add_argument("--record", action="store_true",
                          help="Save a replay of the first seed group per task (requires Pillow)")
    evaluate.add_argument("--quiet", action="store_true", help="Hide live condition progress")
    evaluate.add_argument("--no-open", action="store_true",
                          help="Save the --model report without opening a browser")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ValueError(f"Expected distinct string keys, got {key!r}")
        result[key] = value
    return result


def _config(path):
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        doc = json.loads(text, object_pairs_hook=_unique)
    elif path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ModuleNotFoundError as exc:
            raise ImportError("Install PyYAML with pip install '.[yaml]' or use JSON") from exc

        class JobLoader(yaml.SafeLoader):
            def construct_mapping(self, node, deep=False):
                return _unique(self.construct_pairs(node, deep=deep))

        try:
            doc = yaml.load(text, Loader=JobLoader)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML job file {path}") from exc
    else:
        raise ValueError("Use a .json, .yml or .yaml job file")
    if not isinstance(doc, dict) or doc.get("mode") not in ("demo", "benchmark", "custom"):
        raise ValueError("Choose an explicit mode: demo, benchmark or custom")
    unknown = set(doc) - {"mode", "factory", "output", "run_id"}
    if unknown:
        raise ValueError(f"Unknown job options: {sorted(unknown)}")
    for key, value in doc.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Expected a nonempty string for {key}")
    if doc["mode"] == "demo" and "factory" in doc:
        raise ValueError("Demo jobs use the built-in simulator. Remove the factory key")
    if doc["mode"] != "demo" and "factory" not in doc:
        raise ValueError("Benchmark and custom jobs require a factory such as my_app.job:build")
    if "output" in doc:
        doc["output"] = path.parent / doc["output"]
    return doc


def _factory(reference):
    module, _, name = reference.partition(":")
    if not name.isidentifier() or not all(part.isidentifier() for part in module.split(".")):
        raise ValueError("Use a trusted installed Python module and function, e.g. my_app.job:build")
    builder = getattr(import_module(module), name, None)
    if not callable(builder):
        raise ValueError(f"No callable {name} in {module}")
    job = builder()
    return job if isinstance(job, AbstractContextManager) else nullcontext(job)


def _progress():
    start = monotonic()
    first = None

    def show(event):
        nonlocal first
        n, total = event["completed"], event["total"]
        if first is None:
            first = n - 1
        eta = (monotonic() - start) * (total - n) / (n - first)
        print(f"[{n}/{total}] {event['task']} · {event['seed']} · {event['condition']} "
              f"· {event['status']} · estimated remaining {eta / 60:.1f} min",
              file=sys.stderr, flush=True)

    return show


def _evaluate(args):
    from .benchmark import Benchmark

    if args.model is None and (args.task is not None or args.assets is not None):
        raise ValueError("--task and --assets require --model FILE")
    if args.first_group and args.model is None:
        raise ValueError("--first-group requires --model FILE")
    job = _config(args.config) if args.config else {}
    output = args.output or job.get("output")
    run_id = args.run_id or job.get("run_id")
    if args.record and (args.resume or args.run_id is not None or job.get("run_id") is not None):
        raise ValueError("--record requires a fresh run. Omit --resume, --run-id and any job file run_id.")
    if args.model is not None and output is None and not args.resume and run_id is None:
        output = Path("robotouch-output") / f"{args.model.stem}-{uuid4().hex[:12]}"
    if output is None:
        raise ValueError("Specify --output or set output in the job file")
    if args.resume and not run_id:
        raise ValueError("Resume requires the original --run-id")
    if not args.resume and output.exists():
        raise FileExistsError(f"Output already exists: {output}. Choose a new directory")
    if args.resume and not (output / "progress.jsonl").is_file():
        raise ValueError(f"No checkpoint in {output}")
    if args.model is not None:
        from ._model_file import model_suite

        scope = model_suite(args.model, task=args.task, assets=args.assets)
    elif args.demo or job.get("mode") == "demo":
        scope = nullcontext(Benchmark.demo())
    else:
        scope = _factory(args.factory or job["factory"])
    with scope as suite:
        if not isinstance(suite, Benchmark):
            raise TypeError("The factory must return or yield a Benchmark")
        if args.first_group:
            suite = suite.first_group()
        expected = {"benchmark": "frozen_local", "custom": "custom", "demo": "synthetic"}
        if job and suite.mode != expected[job["mode"]]:
            raise ValueError("Factory mode differs from the requested evaluation mode")
        if not args.quiet:
            if args.model is not None:
                print(f"{args.model} · {next(iter(suite.task_profiles))}", file=sys.stderr)
            print(f"{suite.mode} · {suite.episodes} planned episodes · {output}", file=sys.stderr)
        try:
            results = suite.evaluate(output_dir=output, progress=None if args.quiet else _progress(),
                                     run_id=run_id, resume=args.resume, record=args.record)
        except RuntimeError as error:
            report = output / "report.html"
            if args.model is not None and report.is_file():
                print(f"{error}\nPartial report · {report.resolve().as_uri()}", file=sys.stderr, flush=True)
            raise
        # Isaac Kit can exit the interpreter during native application teardown.
        return _show_results(args, results)


def _open_report(uri: str) -> None:
    """Open a completed local report when a desktop is available."""
    if any(os.environ.get(key) for key in ("SSH_CONNECTION", "SSH_TTY", "CI")):
        return
    if sys.platform not in {"darwin", "win32"} and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return

    import webbrowser

    try:
        if webbrowser.open_new_tab(uri):
            return
    except (OSError, webbrowser.Error):
        pass
    print("Could not open a browser. Use the report link above.", file=sys.stderr)


def run(args):
    if args.command == "list-faults":
        from robotouch.benchmark import DIMENSIONS

        for dimension, faults in DIMENSIONS.items():
            print(dimension)
            for code, name in faults.items():
                print(f"  {code.removesuffix('-s5')}  {name}")
        return 0
    if args.command == "visualize":
        from .visualize import visualize

        path = args.output or Path("previews") / f"{args.fault}.html"
        print(visualize(args.fault, path).resolve())
        return 0
    if args.command == "check-assets":
        from .benchmark import inspect_assets

        print(json.dumps(inspect_assets(args.task, args.assets), indent=2))
        return 0
    if args.command == "report":
        from .report import Results

        return _show_results(args, Results.load(args.input))
    return _evaluate(args)


def _show_results(args, results):
    summary = results.summary()
    coverage = summary["coverage"]
    print(f"{summary['mode']} · {summary['model']} · matched groups "
          f"{coverage['included_groups']}/{coverage['groups']}")
    model_file = getattr(args, "model", None) is not None
    if not model_file:
        print(json.dumps(summary["overall"], indent=2))
    if coverage["included_groups"] < coverage["groups"]:
        print("Inspect exclusions in summary.json and condition outcomes in per_seed.csv.",
              file=sys.stderr)
    location = results.report_path.resolve().as_uri() if model_file else results.report_path
    print(f"Open {location}", flush=True)
    if results.replay_path is not None:
        print(f"Replay {results.replay_path.resolve().as_uri()}", flush=True)
    if model_file and not args.no_open:
        _open_report(location)
    return 0
