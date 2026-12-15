"""Verify local wheel/sdist contents and source parity without extracting or publishing."""

from __future__ import annotations

import argparse
import hashlib
import stat
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

FORBIDDEN_PARTS = {
    ".git",
    ".venv",
    "__pycache__",
    "runs",
    "artifacts",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".ssh",
    ".playwright-cli",
    ".codex",
    ".claude",
    ".agents",
    "temp",
    "tmp",
    "outputs",
    "logs",
    "checkpoints",
    "downloads",
    "AGENTS.md",
    ".DS_Store",
    "node-tokens.json",
    "node-token",
    "id_rsa",
    "id_ed25519",
    ".env",
}
FORBIDDEN_SUFFIXES = {
    ".pyc",
    ".mp4",
    ".npz",
    ".npy",
    ".sqlite",
    ".sqlite-wal",
    ".sqlite-shm",
    ".sqlite-journal",
    ".ckpt",
    ".pt",
    ".pth",
    ".safetensors",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
}


def check_member_names(names: list[str]) -> None:
    if len(names) != len(set(names)):
        raise ValueError("duplicate archive members")
    for name in names:
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or FORBIDDEN_PARTS.intersection(path.parts)
            or path.suffix.lower() in FORBIDDEN_SUFFIXES
            or path.name.startswith(".env.")
        ):
            raise ValueError(f"unexpected archive member: {name}")


def check_archives(root: Path, directory: Path) -> list[dict[str, object]]:
    wheels, sdists = sorted(directory.glob("*.whl")), sorted(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise ValueError(
            "expected exactly one wheel and one sdist in a fresh build directory"
        )
    sources = sorted(
        path
        for path in (root / "src").rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    )
    if not sources:
        raise ValueError("source tree is empty")
    if any(path.is_symlink() for path in sources):
        raise ValueError("source tree must not include symlinks")
    documents = [
        root / name
        for name in (
            "README.md",
            "CONTRIBUTING.md",
            "SECURITY.md",
            "LICENSE",
            "NOTICE",
            "THIRD_PARTY_NOTICES.md",
            "pyproject.toml",
            "uv.lock",
            ".gitignore",
            ".editorconfig",
            ".gitattributes",
        )
    ]
    for folder in ("docs", "examples", "tests", "scripts", ".github"):
        documents.extend(
            path
            for path in (root / folder).rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix in {".py", ".json", ".md", ".csv", ".yaml", ".yml", ".service"}
        )
    reports = []
    for archive in [*wheels, *sdists]:
        wheel = archive.suffix == ".whl"
        if wheel:
            with zipfile.ZipFile(archive) as handle:
                entries = handle.infolist()
                check_member_names([entry.filename for entry in entries])
                if any(stat.S_ISLNK(entry.external_attr >> 16) for entry in entries):
                    raise ValueError("wheel must not include symlinks")
                contents = {
                    entry.filename: handle.read(entry)
                    for entry in entries
                    if not entry.is_dir()
                }
            expected = {str(path.relative_to(root / "src")): path for path in sources}
            metadata = {
                PurePosixPath(name).parts[0]
                for name in contents
                if PurePosixPath(name).parts[0].endswith(".dist-info")
            }
            if len(metadata) != 1:
                raise ValueError("wheel must have one metadata directory")
            metadata_root = next(iter(metadata))
            if any(
                f"{metadata_root}/{name}" not in contents
                for name in ("METADATA", "WHEEL", "RECORD")
            ):
                raise ValueError("wheel metadata is incomplete")
            expected.update(
                {
                    f"{metadata_root}/licenses/{name}": root / name
                    for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md")
                }
            )
        else:
            with tarfile.open(archive) as handle:
                entries = handle.getmembers()
                check_member_names([entry.name for entry in entries])
                if any(not (entry.isfile() or entry.isdir()) for entry in entries):
                    raise ValueError("sdist must not include links or special files")
                contents = {
                    entry.name: handle.extractfile(entry).read()
                    for entry in entries
                    if entry.isfile()
                }
            prefixes = {PurePosixPath(name).parts[0] for name in contents}
            if len(prefixes) != 1:
                raise ValueError("sdist must have one package root")
            prefix = next(iter(prefixes))
            expected = {
                f"{prefix}/{path.relative_to(root)}": path
                for path in [*sources, *documents]
            }
        for name, path in expected.items():
            if contents.get(name) != path.read_bytes():
                raise ValueError(f"missing or changed packaged file: {name}")
        reports.append(
            {
                "archive": archive.name,
                "members": len(contents),
                "source_files": len(sources),
                "python_files": sum(path.suffix == ".py" for path in sources),
                "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            }
        )
    return reports


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    args = parser.parse_args()
    for report in check_archives(args.root, args.directory):
        print(report)
