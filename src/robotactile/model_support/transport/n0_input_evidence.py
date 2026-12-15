"""Opt-in N0 deployment adapters; native inference and cache cadence are unchanged."""

from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any

from robotactile.input_evidence import current_query_context
from robotactile.model_support.torch_input import TorchInputCapture
from robotactile.model_support.transport.input_evidence import (
    call_with_input_evidence,
    serve_with_input_evidence,
)


class EvidenceN0RPC:
    """Relocate the upstream websocket timing addition before strict decoding."""

    def __init__(self, rpc):
        self.rpc = rpc

    def get_server_metadata(self):
        return self.rpc.get_server_metadata()

    def close(self):
        return self.rpc.close()

    def infer(self, observation):
        def exchange(request):
            result = self.rpc.infer(request)
            if isinstance(result, Mapping) and "server_timing" in result:
                result = dict(result)
                timing = result.pop("server_timing")
                native = result.get("response")
                if not isinstance(native, Mapping) or "server_timing" in native:
                    raise ValueError("invalid or conflicting native N0 timing response")
                result["response"] = {**native, "server_timing": timing}
            return result

        return call_with_input_evidence(observation, exchange=exchange)


def _conditioning(args, kwargs):
    import torch

    if not args or not isinstance(args[0], Mapping):
        raise ValueError(
            "N0 transformer conditioning must be the actual first argument"
        )
    return {
        name: args[0][name]
        for name in (
            "timesteps",
            "tactile_global_latent",
            "tactile_local_latent",
            "tactile_sensor_ids",
        )
        if name in args[0] and isinstance(args[0][name], torch.Tensor)
    }


@dataclass(frozen=True)
class N0TactileEncoderBinding:
    """Explicit eager encoder and pure argument selector, resolved by its owner.

    Names must identify the actual branch (for example left/right encoder).
    A shared VAE with ambiguous calls is not a qualified binding; neither shape
    nor invocation order establishes tactile branch identity.
    """

    module: Any
    name: str
    select: Callable[[tuple, dict], Mapping[str, Any]]

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name or not callable(self.select):
            raise ValueError(
                "encoder binding requires an explicit name and pure selector"
            )


def _bounded_encoder_selector(binding, budget, maximum_bytes, maximum_calls):
    """Check actual leaf identity and CPU-copy budget before TorchInputCapture hashes."""

    def select(args, kwargs):
        import torch

        if budget["calls"] >= maximum_calls:
            raise ValueError("tactile encoder capture call budget exhausted")
        budget["calls"] += 1
        selected = binding.select(args, kwargs)
        if not isinstance(selected, Mapping) or not selected:
            raise ValueError("tactile encoder selector requires actual tensor leaves")
        leaves = set()

        def visit(value):
            if isinstance(value, torch.Tensor):
                leaves.add(id(value))
            elif isinstance(value, Mapping):
                for item in value.values():
                    visit(item)
            elif isinstance(value, (tuple, list)):
                for item in value:
                    visit(item)

        visit(args)
        visit(kwargs)
        if any(
            not isinstance(value, torch.Tensor) or id(value) not in leaves
            for value in selected.values()
        ):
            raise ValueError(
                "encoder selector must select actual forward tensors without reconstruction"
            )
        size = sum(value.numel() * value.element_size() for value in selected.values())
        if size > maximum_bytes - budget["bytes"]:
            raise ValueError("tactile encoder capture tensor byte budget exhausted")
        budget["bytes"] += size
        return selected

    return select


class ObservedN0Policy:
    """Capture actual transformer conditioning, including repeated diffusion calls.

    Shared VAE branches are deliberately not inferred from shape or call order.
    Only an explicit initial query prefix retains raw bytes; other queries retain
    summaries. Reset/commit execute once without inheriting query instrumentation.
    Encoder capture has a separate finite prefix: outside it no encoder tensor
    hash, CPU synchronization or byte copy occurs. Within it the aggregate tensor
    byte and call budgets apply across all bound encoders. These limits do not
    alter the existing transformer-conditioning observer's behavior.
    """

    def __init__(
        self,
        server,
        raw_query_limit=0,
        *,
        tactile_encoder_bindings: Sequence[N0TactileEncoderBinding] = (),
        tactile_query_limit: int = 0,
        tactile_raw_query_limit: int = 0,
        tactile_max_tensor_bytes_per_query: int = 8 * 1024 * 1024,
        tactile_max_calls_per_query: int = 4,
    ):
        if type(raw_query_limit) is not int or raw_query_limit < 0:
            raise ValueError("raw_query_limit must be a nonnegative integer")
        self.server = server
        self.raw_query_limit = raw_query_limit
        limits = (
            tactile_query_limit,
            tactile_raw_query_limit,
            tactile_max_tensor_bytes_per_query,
            tactile_max_calls_per_query,
        )
        if any(type(value) is not int or value < 0 for value in limits):
            raise ValueError("tactile capture limits must be nonnegative integers")
        if tactile_raw_query_limit > tactile_query_limit:
            raise ValueError("tactile raw prefix cannot exceed capture prefix")
        bindings = tuple(tactile_encoder_bindings)
        if any(
            not isinstance(binding, N0TactileEncoderBinding) for binding in bindings
        ):
            raise TypeError("tactile capture requires explicit encoder bindings")
        if len({binding.name for binding in bindings}) != len(bindings) or len(
            {id(binding.module) for binding in bindings}
        ) != len(bindings):
            raise ValueError(
                "encoder names and module identities must be unique; shared-VAE branch inference is unsupported"
            )
        if any(
            binding.module is getattr(server, "transformer", None)
            or binding.name == "n0.transformer.conditioning"
            for binding in bindings
        ):
            raise ValueError(
                "tactile encoder binding cannot alias transformer conditioning"
            )
        self.tactile_encoder_bindings = bindings
        self.tactile_query_limit = tactile_query_limit
        self.tactile_raw_query_limit = tactile_raw_query_limit
        self.tactile_max_tensor_bytes_per_query = tactile_max_tensor_bytes_per_query
        self.tactile_max_calls_per_query = tactile_max_calls_per_query
        self.last_tactile_capture_status = {
            "status": "unavailable",
            "reason": "no_query",
        }

    def infer(self, request):
        def native(payload):
            query = current_query_context()
            if query is None:
                return self.server.infer(payload)
            with ExitStack() as stack:
                stack.enter_context(
                    TorchInputCapture(
                        self.server.transformer,
                        name="n0.transformer.conditioning",
                        select=_conditioning,
                        retain_bytes=query.query_index < self.raw_query_limit,
                    )
                )
                if query.query_index < self.tactile_query_limit:
                    budget = {"calls": 0, "bytes": 0}
                    for binding in self.tactile_encoder_bindings:
                        stack.enter_context(
                            TorchInputCapture(
                                binding.module,
                                name=binding.name,
                                select=_bounded_encoder_selector(
                                    binding,
                                    budget,
                                    self.tactile_max_tensor_bytes_per_query,
                                    self.tactile_max_calls_per_query,
                                ),
                                retain_bytes=query.query_index
                                < self.tactile_raw_query_limit,
                            )
                        )
                return self.server.infer(payload)

        self.last_tactile_capture_status = {
            "status": "unavailable",
            "reason": "missing_event",
        }
        result = serve_with_input_evidence(request, infer=native)
        names = {binding.name for binding in self.tactile_encoder_bindings}
        events = [event for event in result["events"] if event["module"] in names]
        observed = {
            event["module"]
            for event in events
            if event["inputs"]
            and event["capture_error"] is None
            and event["call_status"] == "completed"
        }
        complete = (
            bool(names)
            and observed == names
            and all(
                event["capture_error"] is None and event["call_status"] == "completed"
                for event in events
            )
        )
        self.last_tactile_capture_status = dict(
            status="captured" if complete else "unavailable",
            reason="actual_encoder_forward_arguments"
            if complete
            else ("no_binding" if not names else "missing_or_failed_capture"),
            observed_modules=sorted(observed),
            expected_modules=sorted(names),
        )
        return result
