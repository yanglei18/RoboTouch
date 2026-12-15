"""Small developer-alpha surface. Reexports are the original types, not copies.

The 0.x API is not yet a stable SDK. Import internal kernel modules only when
implementing a new validator or an explicitly different input-domain contract.
"""

from robotouch.adapter_config import ConfigField, NativeAdapterSpec
from robotouch.engine import EpisodeLimits, EpisodeResult, EpisodeSpec, run_episode
from robotouch.faults import FaultSession, apply_fault, open_fault
from robotouch.input_evidence import TensorInput, decode_tensor_payload
from robotouch.kernel.closed_loop.delivery import DeliveryFinalization
from robotouch.kernel.contracts import (
    ContactPhase,
    EvaluationRecord,
    ObservationRecord,
    canonical_hash,
)
from robotouch.kernel.manifests import FaultManifest, Observability
from robotouch.model_support.closed_loop.contracts import (
    ActionPlan,
    BackendSignal,
    BackendTransition,
    ExecutionBatch,
    PolicyEpisodeContext,
    PolicyExecution,
    PolicyIdentity,
    ResetReceipt,
)
from robotouch.model_support.closed_loop.interfaces import (
    ClosedLoopPolicy,
    SimulationBackend,
)
from robotouch.model_support.execution.contracts import (
    ActionRejectionPolicy,
    ExecutionRejection,
    RejectionReason,
)
from robotouch.model_support.torch_input import TorchInputCapture
from robotouch.model_support.transport.input_evidence import (
    call_with_input_evidence,
    serve_with_input_evidence,
)
from robotouch.models import (
    decode_native_config,
    native_config_schema,
    native_registry,
)
from robotouch.observations import OpticalSensor, optical_record
from robotouch.registry import AdapterConfig, Registry
from robotouch.resources import ResourceScope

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
