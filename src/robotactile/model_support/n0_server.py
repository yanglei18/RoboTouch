"""One native N0 launcher, optionally recording input evidence.

Run under the existing single-rank torchrun/NodeSupervisor process boundary.
No model code, inference loop, cleanup supervisor or experimental overlays here.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

from robotactile.model_support.n0_normalization import (
    LEGACY_NORMALIZATION,
    NORMALIZATION_REVISIONS,
    check_native_revision,
    validate_normalization_selection,
    verify_normalization_source,
)
from robotactile.model_support.transport.n0_input_evidence import ObservedN0Policy


def server_command(
    *,
    python: Path,
    port: int,
    save_root: Path,
    raw_query_limit: int | None = None,
    normalization_revision: str = LEGACY_NORMALIZATION,
    normalization_source: dict | None = None,
) -> list[str]:
    _options(port, raw_query_limit)
    result = [
        str(python),
        "-m",
        "torch.distributed.run",
        "--standalone",
        "--nproc-per-node=1",
        "--module",
        "robotactile.model_support.n0_server",
        "--port",
        str(port),
        "--save-root",
        str(save_root),
    ]
    if raw_query_limit is not None:
        result += ["--raw-query-limit", str(raw_query_limit)]
    validate_normalization_selection(normalization_revision, normalization_source)
    if normalization_revision != LEGACY_NORMALIZATION:
        result += ["--normalization-revision", normalization_revision]
    if normalization_source is not None:
        result += [
            "--normalization-source",
            json.dumps(normalization_source, sort_keys=True),
        ]
    return result


def load_native_server(normalization_revision: str, normalization_source: dict | None):
    """Select a separately pinned file while retaining native package dependencies."""
    validate_normalization_selection(normalization_revision, normalization_source)
    if normalization_source is None:
        from n0_twam import n0_twam_server

        return n0_twam_server
    name = "n0_twam.n0_twam_server"
    if name in sys.modules:
        raise ValueError("native server already imported before source selection")
    base_spec = importlib.util.find_spec(name)
    if base_spec is None or base_spec.origin is None:
        raise ValueError("original native server source is unavailable")
    selected = verify_normalization_source(Path(base_spec.origin), normalization_source)
    spec = importlib.util.spec_from_file_location(name, selected)
    if spec is None or spec.loader is None:
        raise ValueError("selected native source cannot be loaded")
    native = importlib.util.module_from_spec(spec)
    # Native may resolve sibling modules/assets from __file__. Keep its original
    # checkout location while __spec__.origin identifies the pinned patch file.
    native.__file__ = base_spec.origin
    sys.modules[name] = native
    try:
        spec.loader.exec_module(native)
        check_native_revision(native, normalization_revision)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return native


def _options(port: int, raw_query_limit: int | None) -> None:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("N0 port must be in [1,65535]")
    if raw_query_limit is not None and (
        type(raw_query_limit) is not int or raw_query_limit < 0
    ):
        raise ValueError("raw_query_limit must be a nonnegative integer")


def serve(
    native,
    *,
    port: int,
    save_root: str,
    raw_query_limit: int | None = None,
    normalization_revision: str = LEGACY_NORMALIZATION,
) -> None:
    """Delegate construction, RNG, distributed setup and serving to native.run."""
    _options(port, raw_query_limit)
    check_native_revision(native, normalization_revision)
    placement = tuple(
        int(os.environ.get(name, default))
        for name, default in (("RANK", "0"), ("LOCAL_RANK", "0"), ("WORLD_SIZE", "1"))
    )
    if placement != (0, 0, 1):
        raise ValueError("this deployment recipe supports one native rank per GPU")
    if native.TWAM_CONFIGS["multitask_server"].infer_mode != "server":
        raise ValueError("native configuration must select server mode")
    original = native.run_async_server_mode
    if raw_query_limit is not None:

        def observed(model, *args, **kwargs):
            return original(
                ObservedN0Policy(model, raw_query_limit=raw_query_limit),
                *args,
                **kwargs,
            )

        native.run_async_server_mode = observed
    try:
        native.init_logger()
        native.run(
            argparse.Namespace(
                config_name="multitask_server", port=port, save_root=save_root
            )
        )
    finally:
        native.run_async_server_mode = original


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--save-root", required=True)
    parser.add_argument("--raw-query-limit", type=int)
    parser.add_argument(
        "--normalization-revision",
        choices=NORMALIZATION_REVISIONS,
        default=LEGACY_NORMALIZATION,
    )
    parser.add_argument("--normalization-source", type=json.loads)
    args = parser.parse_args(argv)
    _options(args.port, args.raw_query_limit)
    # Parent binds TWAM_SERVE_* before this import evaluates native configs.
    native = load_native_server(args.normalization_revision, args.normalization_source)
    del args.normalization_source
    serve(native, **vars(args))


if __name__ == "__main__":
    main()
