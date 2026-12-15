"""Actual eager encoder calls; missing torch is an explicit optional-dependency skip."""

import pytest

from robotactile.model_support.transport.input_evidence import SCHEMA
from robotactile.model_support.transport.n0_input_evidence import (
    N0TactileEncoderBinding,
    ObservedN0Policy,
)


def request(index=0, payload=None):
    return dict(
        schema=SCHEMA,
        request_nonce="a" * 32,
        query=dict(
            episode_id="toy",
            query_index=index,
            observation_index=index,
            delivered_observation_sha256="b" * 64,
        )
        if index is not None
        else None,
        payload=payload,
    )


def server_fixture():
    torch = pytest.importorskip("torch")

    class Encoder(torch.nn.Module):
        def forward(self, value):
            return value + 1

    class Transformer(torch.nn.Module):
        def forward(self, conditioning):
            return conditioning["tactile_local_latent"].sum().item()

    class Server:
        def __init__(self):
            self.encoder = Encoder()
            self.transformer = Transformer()
            self.calls = 0

        def infer(self, payload):
            self.calls += 1
            if payload.get("command") in {"reset", "commit"}:
                return payload["command"]
            latent = (
                self.encoder(payload["tensor"])
                if payload.get("encode", True)
                else payload["tensor"]
            )
            return self.transformer(dict(tactile_local_latent=latent))

    server = Server()
    return torch, server


def test_actual_encoder_prefix_controls_hash_and_bytes():
    torch, server = server_fixture()
    selected = []

    def selector(args, kwargs):
        selected.append(args[0])
        return {"left_tactile": args[0]}

    binding = N0TactileEncoderBinding(
        server.encoder, "n0.tactile.left_encoder", selector
    )
    policy = ObservedN0Policy(
        server,
        tactile_encoder_bindings=[binding],
        tactile_query_limit=2,
        tactile_raw_query_limit=1,
    )
    tensor = torch.arange(6, dtype=torch.float32).reshape(2, 3)
    outputs = [policy.infer(request(i, dict(tensor=tensor))) for i in range(3)]
    events = [
        [e for e in result["events"] if e["module"] == binding.name]
        for result in outputs
    ]
    assert len(selected) == 2
    assert selected[0] is tensor
    assert events[0][0]["inputs"][0]["payload_base64"] is not None
    assert events[1][0]["inputs"][0]["payload_base64"] is None
    assert events[2] == []
    assert all(
        len(
            [
                e
                for e in result["events"]
                if e["module"] == "n0.transformer.conditioning"
            ]
        )
        == 1
        for result in outputs
    )
    assert server.calls == 3
    assert policy.last_tactile_capture_status["status"] == "unavailable"
    assert "forward" not in server.encoder.__dict__


@pytest.mark.parametrize(
    "mode", ["byte_limit", "reconstruction", "missing_event", "unbound"]
)
def test_unavailable_never_substitutes_observation_copy(mode):
    torch, server = server_fixture()

    def selector(args, kwargs):
        return {"actual": args[0].clone() if mode == "reconstruction" else args[0]}

    binding = N0TactileEncoderBinding(server.encoder, "explicit_encoder", selector)
    policy = ObservedN0Policy(
        server,
        tactile_encoder_bindings=[] if mode == "unbound" else [binding],
        tactile_query_limit=1,
        tactile_max_tensor_bytes_per_query=0 if mode == "byte_limit" else 1024,
    )
    result = policy.infer(
        request(0, dict(tensor=torch.ones(2), encode=mode != "missing_event"))
    )
    assert result["response"] == (2 if mode == "missing_event" else 4)
    assert server.calls == 1
    assert policy.last_tactile_capture_status["status"] == "unavailable"
    encoder = [event for event in result["events"] if event["module"] == binding.name]
    assert not encoder or (encoder[0]["capture_error"] and not encoder[0]["inputs"])


def test_nonquery_reset_commit_are_each_called_once_without_capture():
    _, server = server_fixture()
    binding = N0TactileEncoderBinding(
        server.encoder, "actual_encoder", lambda args, kwargs: {"image": args[0]}
    )
    policy = ObservedN0Policy(
        server, tactile_encoder_bindings=[binding], tactile_query_limit=2
    )
    for command in ("reset", "commit"):
        result = policy.infer(request(None, dict(command=command)))
        assert result["response"] == command
        assert result["events"] == []
    assert server.calls == 2


def test_capture_limits_validate_without_torch():
    with pytest.raises(ValueError, match="prefix"):
        ObservedN0Policy(object(), tactile_query_limit=1, tactile_raw_query_limit=2)
    with pytest.raises(ValueError, match="nonnegative"):
        ObservedN0Policy(object(), tactile_query_limit=True)
