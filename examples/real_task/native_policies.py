"""Build native policies for an existing closed-loop runner and model server."""

from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path

from robotouch.api import AdapterConfig, ClosedLoopPolicy, PolicyIdentity, native_registry
from robotouch.model_support.policies.n0_input_profile import (
    N0_LIVE_UNIVTAC_INPUT_PROFILE,
)
from robotouch.model_support.transport.ftp1 import OfficialFTP1PolicyClient
from robotouch.model_support.transport.n0_official import (
    OfficialN0Client,
    load_official_n0_rpc,
)


def build_ftp1(
    identity: PolicyIdentity,
    *,
    task_id: str,
    endpoint: str,
    expected_metadata: Mapping[str, object],
) -> ClosedLoopPolicy:
    """Use the released task's prompt and camera routing."""
    metadata = dict(expected_metadata)
    if metadata.get("task_id") != task_id:
        raise ValueError("FTP-1 worker metadata belongs to another task")
    if metadata.get("checkpoint_sha256") != identity.checkpoint_sha256:
        raise ValueError("FTP-1 worker metadata belongs to another checkpoint")

    def client() -> OfficialFTP1PolicyClient:
        return OfficialFTP1PolicyClient(endpoint, expected_metadata=metadata)

    config = AdapterConfig.from_dict(
        "ftp1", {"identity": asdict(identity), "parameters": {"task_id": task_id}}
    )
    return native_registry({"ftp1": client}).create(config)


def build_n0_twam(
    identity: PolicyIdentity, *, source_root: Path, host: str, port: int
) -> ClosedLoopPolicy:
    """Use live UniVTAC RGB and the released 12-action-per-frame server."""

    def client() -> OfficialN0Client:
        rpc = load_official_n0_rpc(source_root=source_root, host=host, port=port)
        return OfficialN0Client(rpc)

    profile = N0_LIVE_UNIVTAC_INPUT_PROFILE
    parameters = {
        "input_profile": {
            "profile_id": profile.profile_id,
            "source_color_domain": profile.source_color_domain.value,
        }
    }
    config = AdapterConfig.from_dict(
        "n0_twam", {"identity": asdict(identity), "parameters": parameters}
    )
    return native_registry({"n0_twam": client}).create(config)
