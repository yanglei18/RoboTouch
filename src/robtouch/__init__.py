"""RobTouch array previews and access to the existing evaluation interfaces."""

from robotactile import __version__, api, benchmark
from robotactile.kernel.contracts import ContactPhase
from robotactile.kernel.rest_references import RestReferenceBundle

from ._profile import load_default_contract
from .evaluation import evaluate_pair
from .stream import DeliveredFrame, TactileFault

__all__ = [
    "ContactPhase",
    "DeliveredFrame",
    "RestReferenceBundle",
    "TactileFault",
    "__version__",
    "api",
    "benchmark",
    "evaluate_pair",
    "load_default_contract",
]
