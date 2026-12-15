"""RobTouch array previews and access to the existing evaluation interfaces."""

from robotactile import __version__, api, benchmark
from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.rest_references import RestReferenceBundle

from ._profile import load_default_contract
from .evaluation import evaluate_pair
from .stream import DeliveredFrame, TactileFault
from .suite import BenchmarkTask, evaluate_all
from .torch_policy import TorchPolicy

__all__ = [
    "BenchmarkTask",
    "ContactPhase",
    "DeliveredFrame",
    "RestReferenceBundle",
    "TactileFault",
    "TorchPolicy",
    "__version__",
    "api",
    "benchmark",
    "evaluate_all",
    "evaluate_pair",
    "load_default_contract",
]
