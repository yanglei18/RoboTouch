"""Install one or all eight 120 Hz task bundles from the checkout or a supplied source."""

import argparse
import hashlib
import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from _downloads import download

from robotouch import inspect_assets

ROOT = Path(__file__).resolve().parents[1]
LINEAGE = ROOT / "examples/reproduction/model-lineage.json"
PORTABLE = json.loads((ROOT / "examples/real_task/task-inputs.json").read_text(encoding="utf-8"))
BUNDLE = ROOT / "resources/RoboTouch-120Hz-tasks.zip"
MIRROR = "https://raw.githubusercontent.com/yanglei18/RoboTouch/v0.1.0a4/resources/" + BUNDLE.name
FILES = ("protocol.json", "rest-reference.json")
MAX_JSON = 4 * 1024**2
MAX_ZIP = 32 * 1024**2


def read_input(source: Path | ZipFile, task: str, name: str) -> bytes:
    member = f"{task}/{name}"
    if isinstance(source, ZipFile):
        if source.namelist().count(member) != 1:
            raise ValueError(f"Expected exactly one {member} in the ZIP")
        stream = source.open(member)
    else:
        path = source / member
        if name == "rest-reference.json" and not path.exists():
            path = source / task / "control" / name
        stream = path.open("rb")
    with stream:
        data = stream.read(MAX_JSON + 1)
    if len(data) > MAX_JSON:
        raise ValueError(f"Unexpected file size for {member}")
    return data


def check_task(task: str, folder: Path, pin: dict) -> None:
    digest = hashlib.sha256((folder / "protocol.json").read_bytes()).hexdigest()
    if digest not in (pin["file_sha256"], PORTABLE["protocols"][task]):
        raise ValueError(f"{task}: unrecognized protocol.json. Use an unmodified task bundle.")
    info = inspect_assets(task, folder)
    if info["rest_sha256"] != pin["rest_reference_sha256"] or info["profile"] != "120hz":
        raise ValueError(f"{task}: expected the matching 120 Hz rest reference")


def install(location: str | None, output: Path, tasks: dict) -> None:
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as tmp, ExitStack() as stack:
        stage = Path(tmp)
        if location is None:
            path = BUNDLE
            if not path.exists():
                path = stage / BUNDLE.name
                download(MIRROR, path, limit=MAX_ZIP, sha256=PORTABLE["archive_sha256"])
            elif hashlib.sha256(path.read_bytes()).hexdigest() != PORTABLE["archive_sha256"]:
                raise ValueError(f"Unexpected task archive digest. Restore {BUNDLE.name} from Git.")
        elif "://" in location:
            path = stage / "tasks.zip"
            download(location, path, limit=MAX_ZIP)
        else:
            path = Path(location).expanduser()
        source = path if path.is_dir() else stack.enter_context(ZipFile(path))
        # Validate the whole selection before making any new task folder visible.
        for task, record in tasks.items():
            target = output / task
            if target.is_symlink():
                raise ValueError(f"Refusing a linked destination: {target}")
            if target.exists():
                check_task(task, target, record["protocol"])
                continue
            folder = stage / task
            folder.mkdir()
            for name in FILES:
                (folder / name).write_bytes(read_input(source, task, name))
            check_task(task, folder, record["protocol"])
        for task in tasks:
            folder = stage / task
            if folder.exists():
                folder.rename(output / task)
            print(f"Ready: {output / task} (100 seeds, 15 conditions)")


def prepare(task: str | None, *, location: str | None = None, output: Path = Path("assets")) -> None:
    tasks = json.loads(LINEAGE.read_text(encoding="utf-8"))["models"]["act"]["tasks"]
    selected = tasks if task is None else {task: tasks[task]}
    install(location, output.expanduser(), selected)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", help="Optional parent of task folders, local ZIP or HTTPS ZIP URL")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--task", choices=sorted(PORTABLE["protocols"]))
    selection.add_argument("--all", action="store_true", help="Prepare all eight tasks")
    parser.add_argument("--output", type=Path, default=Path("assets"), help="Parent folder (default: assets)")
    args = parser.parse_args()
    try:
        prepare(args.task, location=args.source, output=args.output)
    except (BadZipFile, OSError, ValueError, KeyError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
