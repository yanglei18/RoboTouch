"""Load a trusted user policy for a local evaluation, without registering a model."""

from __future__ import annotations

import hashlib
import os
import sys
from contextlib import contextmanager
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from uuid import uuid4

from robotouch import api
from robotouch.model_support.action_specs import QPOS8_ACTION_SPEC

from .adapters import Policy
from .benchmark import Benchmark


@contextmanager
def _module(path: Path):
    """Keep the module available for dataclasses and delayed imports during the run."""
    if path.suffix != ".py" or not path.is_file():
        raise ValueError(f"--model expects a trusted Python file such as my_policy.py, got {path}")
    name = f"_robotouch_model_{uuid4().hex}"
    spec = spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot import model file {path}")
    module = module_from_spec(spec)
    sys.modules[name] = module
    # A user may keep the model architecture beside the entry point.
    directory = str(path.parent)
    sys.path.insert(0, directory)
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(name, None)
        if directory in sys.path:
            sys.path.remove(directory)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class _Predictor:
    """Expose predict as a callable and preserve the model's optional episode hooks."""

    def __init__(self, model):
        self.model = model

    def __call__(self, obs):
        return self.model.predict(obs)

    def __getattr__(self, name):
        return getattr(self.model, name)


def _policy(module, path: Path):
    factory = getattr(module, "make_policy", None)
    cls = getattr(module, "MyPolicy", None)
    if factory is not None:
        if not callable(factory) or cls is not None:
            raise ValueError(f"{path}: export either make_policy(scope) or MyPolicy")
        return factory
    if not isinstance(cls, type) or not callable(getattr(cls, "predict", None)):
        raise ValueError(f"{path}: define MyPolicy.predict(self, obs) or export make_policy(scope)")

    source = _digest(path)
    weights = getattr(module, "CHECKPOINT", None)
    checkpoint = path.parent / Path(weights).expanduser() if weights is not None else None
    identity = api.PolicyIdentity(
        system_id=getattr(module, "MODEL_ID", path.stem),
        checkpoint_sha256=_digest(checkpoint) if checkpoint else source,
        config_sha256=api.canonical_hash({
            "source": source, "model_config": getattr(module, "MODEL_CONFIG", {}),
            "weights": "file" if checkpoint else "code_only",
        }),
        action_spec=QPOS8_ACTION_SPEC,
        consumes_tactile=getattr(module, "CONSUMES_TACTILE", True),
        supports_structural_absence=getattr(module, "SUPPORTS_MISSING_TOUCH", False),
    )
    return Policy(lambda scope: _Predictor(cls()), identity=identity)


@contextmanager
def model_suite(path: Path, *, task: str | None, assets: Path | None):
    """Use the existing synthetic or frozen runner. Never switch modes on error."""
    path = path.expanduser().resolve()
    with _module(path) as module:
        selected = task if task is not None else getattr(module, "TASK", None)
        if not isinstance(selected, str) or not selected.strip():
            raise ValueError('Set TASK in the model file or use --task, e.g. --task insert_hole')
        if selected == "demo_contact":
            if assets is not None:
                raise ValueError("demo_contact uses synthetic inputs. Remove --assets")
            yield Benchmark.demo(model=_policy(module, path))
            return

        from robotouch.integrations.univtac_backend import build_univtac_backend_config

        from ._univtac import local_univtac

        config = build_univtac_backend_config(selected)
        root = os.environ.get("UNIVTAC_ROOT", "").strip()
        if not root or not Path(root).expanduser().is_dir():
            raise ValueError("Set UNIVTAC_ROOT to your UniVTAC checkout. See examples/real_task/README.md")
        bundle = assets or Path(os.environ.get("ROBOTOUCH_ASSETS") or Path("assets") / selected)
        runtime = Path(os.environ.get("ROBOTOUCH_RUNTIME") or "robotouch-output/.runtime")
        with local_univtac(
            config, _policy(module, path), assets=bundle.expanduser().resolve(),
            upstream=Path(root).expanduser().resolve(),
            work=runtime.expanduser().resolve() / uuid4().hex,
        ) as suite:
            yield suite
