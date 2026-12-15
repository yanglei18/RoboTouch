"""Optional UniVTAC backend; no Isaac, torch or legacy checkout import at import time.

Supply a source-bound task runtime to UniVTACIsaacBackend, then use the common
episode engine. App launch and model services remain caller-owned resources.
"""

from .backend import UniVTACIsaacBackend, UniVTACTaskRuntime
from .contracts import build_univtac_backend_config
from .reset import validate_initial_state

__all__ = [
    "UniVTACIsaacBackend",
    "UniVTACTaskRuntime",
    "build_univtac_backend_config",
    "validate_initial_state",
]
