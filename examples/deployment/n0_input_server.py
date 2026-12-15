"""Compatibility example; observed startup delegates to the packaged launcher."""

from __future__ import annotations

import sys

from robotactile.model_support.n0_normalization import LEGACY_NORMALIZATION
from robotactile.model_support.n0_server import main as _main
from robotactile.model_support.n0_server import serve as _serve


def serve(
    native,
    *,
    port: int,
    save_root: str,
    raw_query_limit: int = 0,
    normalization_revision: str = LEGACY_NORMALIZATION,
) -> None:
    _serve(
        native,
        port=port,
        save_root=save_root,
        raw_query_limit=raw_query_limit,
        normalization_revision=normalization_revision,
    )


def main() -> None:
    args = sys.argv[1:]
    if not any(
        arg == "--raw-query-limit" or arg.startswith("--raw-query-limit=")
        for arg in args
    ):
        args += ["--raw-query-limit", "0"]
    _main(args)


if __name__ == "__main__":
    main()
