"""Small developer-alpha surface. Reexports are the original types, not copies.

The 0.x API is not yet a stable SDK. Import internal kernel modules only when
implementing a new validator or an explicitly different input-domain contract.
"""

from robotactile.adapter_config import ConfigField, NativeAdapterSpec
from robotactile.engine import EpisodeLimits, EpisodeResult, EpisodeSpec, run_episode
from robotactile.faults import FaultSession, apply_fault, open_fault
from robotactile.input_evidence import TensorInput, decode_tensor_payload
from robotactile.kernel.closed_loop.delivery import DeliveryFinalization
from robotactile.kernel.contracts import (
    ContactPhase,
    EvaluationRecord,
    ObservationRecord,
    canonical_hash,
)
from robotactile.kernel.manifests import FaultManifest, Observability
from robotactile.model_support.closed_loop.contracts import (
    ActionPlan,
    BackendSignal,
    BackendTransition,
    ExecutionBatch,
    PolicyEpisodeContext,
    PolicyExecution,
    PolicyIdentity,
    ResetReceipt,
)
from robotactile.model_support.closed_loop.interfaces import (
    ClosedLoopPolicy,
    SimulationBackend,
)
from robotactile.model_support.execution.contracts import (
    ActionRejectionPolicy,
    ExecutionRejection,
    RejectionReason,
)
from robotactile.model_support.torch_input import TorchInputCapture
from robotactile.model_support.transport.input_evidence import (
    call_with_input_evidence,
    serve_with_input_evidence,
)
from robotactile.models import (
    decode_native_config,
    native_config_schema,
    native_registry,
)
from robotactile.observations import OpticalSensor, optical_record
from robotactile.registry import AdapterConfig, Registry
from robotactile.resources import ResourceScope

__all__ = [
    "ActionPlan",
    "ActionRejectionPolicy",
    "AdapterConfig",
    "BackendSignal",
    "BackendTransition",
    "ClosedLoopPolicy",
    "ContactPhase",
    "ConfigField",
    "DeliveryFinalization",
    "EpisodeLimits",
    "EpisodeResult",
    "EpisodeSpec",
    "EvaluationRecord",
    "ExecutionBatch",
    "ExecutionRejection",
    "FaultManifest",
    "FaultSession",
    "NativeAdapterSpec",
    "Observability",
    "ObservationRecord",
    "OpticalSensor",
    "PolicyEpisodeContext",
    "PolicyExecution",
    "PolicyIdentity",
    "Registry",
    "RejectionReason",
    "ResetReceipt",
    "ResourceScope",
    "SimulationBackend",
    "TensorInput",
    "TorchInputCapture",
    "apply_fault",
    "canonical_hash",
    "call_with_input_evidence",
    "open_fault",
    "optical_record",
    "run_episode",
    "serve_with_input_evidence",
    "decode_native_config",
    "decode_tensor_payload",
    "native_config_schema",
    "native_registry",
]
