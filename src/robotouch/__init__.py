"""RoboTouch public API. Importing the package starts no model or simulator."""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import api as api
    from . import benchmark as benchmark
    from .kernel.contracts import ContactPhase as ContactPhase
    from .kernel.rest_references import RestReferenceBundle as RestReferenceBundle
    from .sdk._profile import load_default_contract as load_default_contract
    from .sdk.adapters import Environment as Environment
    from .sdk.adapters import Policy as Policy
    from .sdk.benchmark import Benchmark as Benchmark
    from .sdk.benchmark import inspect_assets as inspect_assets
    from .sdk.evaluation import evaluate_pair as evaluate_pair
    from .sdk.replay import combine_replays as combine_replays
    from .sdk.report import Results as Results
    from .sdk.stream import DeliveredFrame as DeliveredFrame
    from .sdk.stream import TactileFault as TactileFault
    from .sdk.suite import BenchmarkTask as BenchmarkTask
    from .sdk.suite import evaluate_all as evaluate_all
    from .sdk.torch_policy import TorchPolicy as TorchPolicy

__version__ = "0.1.0a4"

# Keep CLI tools and workers light. The SDK and engine share the same types.
_EXPORTS = {
    "Benchmark": ".sdk.benchmark",
    "BenchmarkTask": ".sdk.suite",
    "ContactPhase": ".kernel.contracts",
    "DeliveredFrame": ".sdk.stream",
    "Environment": ".sdk.adapters",
    "Policy": ".sdk.adapters",
    "RestReferenceBundle": ".kernel.rest_references",
    "Results": ".sdk.report",
    "TactileFault": ".sdk.stream",
    "TorchPolicy": ".sdk.torch_policy",
    "combine_replays": ".sdk.replay",
    "evaluate_all": ".sdk.suite",
    "evaluate_pair": ".sdk.evaluation",
    "inspect_assets": ".sdk.benchmark",
    "load_default_contract": ".sdk._profile",
}
__all__ = [*_EXPORTS, "__version__", "api", "benchmark"]


def __getattr__(name: str):
    if name in {"api", "benchmark"}:
        return import_module(f".{name}", __name__)
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(_EXPORTS[name], __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
