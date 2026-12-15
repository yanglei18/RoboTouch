"""Export a source-only snapshot without building, testing or publishing it."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

from check_release import (
    FORBIDDEN_PARTS,
    FORBIDDEN_SUFFIXES,
    check_member_names,
)

PUBLIC_DIRECTORIES = ("src", "examples", "docs", "tests", "scripts", ".github")
PUBLIC_FILES = (
    "pyproject.toml",
    "uv.lock",
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    ".gitignore",
    ".editorconfig",
    ".gitattributes",
)
LOCAL_DIRECTORIES = FORBIDDEN_PARTS | {".uv-cache", "build", "dist", "htmlcov"}


def source_files(root: Path) -> list[Path]:
    """Select public roots; never traverse links or local output directories."""
    files = [root / name for name in PUBLIC_FILES]
    for folder in PUBLIC_DIRECTORIES:
        base = root / folder
        if base.is_symlink() or not base.is_dir():
            raise ValueError(f"missing or linked public source directory: {folder}")
        for current, directories, names in os.walk(base, followlinks=False):
            parent = Path(current)
            directories[:] = sorted(d for d in directories if d not in LOCAL_DIRECTORIES)
            if any((parent / d).is_symlink() for d in directories):
                raise ValueError(f"linked source directory in {parent.relative_to(root)}")
            for name in sorted(names):
                path = parent / name
                if (
                    name in FORBIDDEN_PARTS
                    or name.startswith(".env.")
                    or path.suffix.lower() in FORBIDDEN_SUFFIXES
                ):
                    continue
                files.append(path)
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"source entry must be a regular file: {path.relative_to(root)}")
    check_member_names([path.relative_to(root).as_posix() for path in files])
    return sorted(files)


def export_source(root: Path, output: Path) -> dict[str, object]:
    root = root.resolve(strict=True)
    output = output.resolve()
    if output.is_relative_to(root):
        raise ValueError("write source snapshots outside the checkout")
    if not output.name.endswith(".tar.gz"):
        raise ValueError("output must end in .tar.gz")
    manifest = output.with_name(output.name + ".manifest.json")
    if output.exists() or manifest.exists():
        raise FileExistsError("choose a new output path; snapshots are never overwritten")
    files = source_files(root)
    output.parent.mkdir(parents=True, exist_ok=True)
    entries = []
    with output.open("xb") as stream, tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for path in files:
            relative = path.relative_to(root).as_posix()
            payload = path.read_bytes()
            info = tarfile.TarInfo(f"robotactile-next/{relative}")
            info.size = len(payload)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(payload))
            entries.append(
                {"path": relative, "bytes": len(payload),
                 "sha256": hashlib.sha256(payload).hexdigest()}
            )
    result = {
        "schema": "robotactile.source-snapshot.v1",
        "kind": "source_only_not_a_validated_distribution",
        "archive": output.name,
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "files": entries,
    }
    with manifest.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    return {
        "archive": str(output), "manifest": str(manifest),
        "files": len(entries), "sha256": result["sha256"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    print(json.dumps(export_source(args.root, args.output), indent=2))


if __name__ == "__main__":
    main()
