"""Explicit N0 tactile revisions and a fail-closed native source preparation tool.

This creates a new source file; it never changes an installed server in place.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath

from robotactile.protocol import require_sha256

LEGACY_NORMALIZATION = "legacy_chunk_max_v0"
UINT8_NORMALIZATION = "uint8_fixed_255_v1"
NORMALIZATION_REVISIONS = (LEGACY_NORMALIZATION, UINT8_NORMALIZATION)
NATIVE_REVISION_ATTRIBUTE = "ROBOTACTILE_TACTILE_NORMALIZATION_REVISION"


def patch_native_source(source: str, *, expected_sha256: str) -> str:
    """Patch only the pinned native tactile ingress and scale assignment.

    The corrected ingress accepts uint8 only, before native converts to float.
    Float [0,1] callers must retain their original source/profile; their domain
    must never be inferred from dark pixels or from the converted float tensor.
    """
    if hashlib.sha256(source.encode()).hexdigest() != expected_sha256:
        raise ValueError("native source differs from the caller's SHA256 pin")
    if NATIVE_REVISION_ATTRIBUTE in source:
        raise ValueError("native source already declares a normalization revision")
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    edits = []
    replacements = {
        "_preprocess_single_tactile_frame": (
            "        frame = np.asarray(frame)\n",
            "        frame = np.asarray(frame)\n"
            "        if frame.dtype != np.uint8:\n"
            "            raise ValueError('uint8_fixed_255_v1 requires uint8 tactile frames')\n",
        ),
        "_encode_tactile_obs": (
            "        scale = 255.0 if float(tactile_tensor.max()) > 1.5 else 1.0\n",
            "        scale = 255.0  # uint8_fixed_255_v1; never infer from chunk content\n",
        ),
    }
    for name, (old, new) in replacements.items():
        methods = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == name
        ]
        if len(methods) != 1:
            raise ValueError(f"expected one native method: {name}")
        method = methods[0]
        start, stop = method.lineno - 1, method.end_lineno
        segment = "".join(lines[start:stop])
        if segment.count(old) != 1:
            raise ValueError(f"unsupported native source in {name}")
        edits.append((start, stop, segment.replace(old, new)))
    for start, stop, replacement in sorted(edits, reverse=True):
        lines[start:stop] = [replacement]
    result = "".join(lines) + (
        f"\n{NATIVE_REVISION_ATTRIBUTE} = {UINT8_NORMALIZATION!r}\n"
        f"ROBOTACTILE_TACTILE_NORMALIZATION_BASE_SHA256 = {expected_sha256!r}\n"
    )
    ast.parse(result)
    return result


def check_native_revision(native: object, revision: str) -> None:
    """A launch must explicitly agree with the selected native source revision."""
    if revision not in NORMALIZATION_REVISIONS:
        raise ValueError("unsupported N0 normalization revision")
    actual = getattr(native, NATIVE_REVISION_ATTRIBUTE, LEGACY_NORMALIZATION)
    if actual != revision:
        raise ValueError(f"N0 normalization revision mismatch: {actual} != {revision}")


def validate_normalization_selection(
    revision: str, source: dict | None, *, require_source: bool = False
) -> None:
    """Validate explicit selection without importing native code or reading assets."""
    if revision not in NORMALIZATION_REVISIONS:
        raise ValueError("unsupported N0 normalization revision")
    if source is None:
        if require_source and revision == UINT8_NORMALIZATION:
            raise ValueError(
                "fixed normalization requires an independently pinned native source"
            )
        return
    if revision != UINT8_NORMALIZATION:
        raise ValueError("independent native source requires uint8_fixed_255_v1")
    if not isinstance(source, dict) or set(source) != {"path", "sha256", "base_sha256"}:
        raise ValueError(
            "native normalization source requires path, sha256, base_sha256"
        )
    value = source["path"]
    if not isinstance(value, str):
        raise ValueError("native normalization source path must be absolute POSIX")
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or path == PurePosixPath("/")
        or str(path) != value
        or ".." in path.parts
        or value.startswith("//")
        or "\\" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError(
            "native normalization source path must be canonical absolute POSIX"
        )
    require_sha256(source["sha256"])
    require_sha256(source["base_sha256"])


def verify_normalization_source(base_server: Path, source: dict) -> Path:
    """Read-only preflight; the selected file must be exactly our pinned patch.

    Original checkout/asset-manifest validation remains the bridge's existing
    responsibility. The selected file must be outside that checkout.
    """
    validate_normalization_selection(UINT8_NORMALIZATION, source, require_source=True)
    base_server = base_server.resolve(strict=True)
    selected = Path(source["path"])
    if selected.resolve(strict=True) != selected or not selected.is_file():
        raise ValueError("native normalization source must be an explicit real file")
    if selected.is_relative_to(base_server.parent.parent):
        raise ValueError(
            "native normalization source must be outside the original checkout"
        )
    original = base_server.read_bytes().decode("utf-8")
    expected = patch_native_source(original, expected_sha256=source["base_sha256"])
    actual = selected.read_bytes()
    if hashlib.sha256(actual).hexdigest() != source["sha256"]:
        raise ValueError("native normalization source SHA256 mismatch")
    if actual != expected.encode():
        raise ValueError(
            "native normalization source is not the exact authorized patch"
        )
    return selected


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--output-sha256")
    args = parser.parse_args(argv)
    if args.verify_only:
        if args.output_sha256 is None:
            parser.error("--verify-only requires --output-sha256")
        verify_normalization_source(
            args.source,
            {
                "path": str(args.output.absolute()),
                "sha256": args.output_sha256,
                "base_sha256": args.source_sha256,
            },
        )
        print(
            json.dumps(
                {"verified": True, "normalization_revision": UINT8_NORMALIZATION}
            )
        )
        return
    if args.output_sha256 is not None:
        parser.error("--output-sha256 is only used with --verify-only")
    source = args.source.read_bytes().decode("utf-8")
    patched = patch_native_source(source, expected_sha256=args.source_sha256)
    # Exclusive creation also rejects the source path and existing deployment packs.
    with args.output.open("x", encoding="utf-8", newline="") as stream:
        stream.write(patched)
    print(
        json.dumps(
            {
                "normalization_revision": UINT8_NORMALIZATION,
                "source_sha256": args.source_sha256,
                "output_sha256": hashlib.sha256(patched.encode()).hexdigest(),
                "output": str(args.output.resolve()),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
