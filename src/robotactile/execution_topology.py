"""Startup-only, queue-bound authorization for additional execution nodes."""

import json
import os
import stat
from copy import deepcopy

from robotactile.protocol import FrozenProtocol, content_hash

SCHEMA = "robotactile.execution-topology.v1"
MAX_BYTES = 1024 * 1024
NODE_INFRA_FIELDS = frozenset({
    "node_id", "lanes", "node_state", "controller_state", "artifact_store",
    "exchange_dir", "limits", "storage_budget", "poll_s", "probe_python",
    "probe_user", "executor_backend", "publication_workers", "handoff_sources",
})


def load_execution_topology(plan):
    source = os.environ.get("ROBOTACTILE_EXECUTION_TOPOLOGY")
    if not source:
        return None
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or not 0 < info.st_size < MAX_BYTES):
            raise ValueError("execution topology requires an owned 0600 file below 1 MiB")
        payload = stream.read(MAX_BYTES)
        if len(payload) >= MAX_BYTES:
            raise ValueError("execution topology exceeds size bound")
    overlay = json.loads(payload)
    effective_execution_plan(plan, overlay)
    return overlay


def effective_execution_plan(plan, overlay):
    """Keep science and original nodes verbatim; inherit only compatible profiles."""
    effective = deepcopy(plan)
    if overlay is None:
        return effective
    if len(json.dumps(overlay).encode("utf-8")) >= MAX_BYTES:
        raise ValueError("execution topology exceeds size bound")
    if (not isinstance(overlay, dict)
            or set(overlay) != {"schema", "queue_sha256", "nodes", "profiles"}
            or overlay["schema"] != SCHEMA
            or overlay["queue_sha256"] != content_hash(plan)
            or not isinstance(overlay["nodes"], dict)
            or not overlay["nodes"]
            or set(overlay["nodes"]) & set(plan["nodes"])
            or not isinstance(overlay["profiles"], dict)):
        raise ValueError("topology must bind the frozen queue and only add new nodes")
    for node_id, node in overlay["nodes"].items():
        if (not isinstance(node, dict) or node.get("node_id") != node_id
                or node.get("handoff_sources", [])):
            raise ValueError("new topology nodes cannot introduce retired writer sources")
        fixed = {key: value for key, value in node.items() if key not in NODE_INFRA_FIELDS}
        if not any(fixed == {
                key: value for key, value in original.items() if key not in NODE_INFRA_FIELDS
        } for original in plan["nodes"].values()):
            raise ValueError("new node must preserve original validation and retry configuration")
        # Infrastructure validation and globally unique physical GPU ownership
        # are enforced by the original validate_queue on the effective plan.
        effective["nodes"][node_id] = deepcopy(node)
    identities = {
        FrozenProtocol.from_dict(context["protocol"]).sha256
        for context in plan["contexts"]
    }
    if set(overlay["profiles"]) != identities:
        raise ValueError("topology requires an explicit profile for every frozen context")
    for context in effective["contexts"]:
        identity = FrozenProtocol.from_dict(context["protocol"]).sha256
        profiles = overlay["profiles"][identity]
        if not isinstance(profiles, dict) or set(profiles) != set(overlay["nodes"]):
            raise ValueError("each context must explicitly authorize every added node")
        for node_id, specification in profiles.items():
            if (not isinstance(specification, dict)
                    or set(specification) != {"inherit_node", "overrides"}
                    or specification["inherit_node"] not in plan["nodes"]
                    or specification["inherit_node"] not in context["profiles"]):
                raise ValueError("new node must inherit an original compatible profile")
            original = context["profiles"][specification["inherit_node"]]
            overrides = specification["overrides"]
            if (not isinstance(overrides, dict)
                    or set(overrides) - {"binding_defaults", "factory", "factory_sha256", "user"}):
                raise ValueError("only execution infrastructure profile overrides allowed")
            defaults = overrides.get("binding_defaults", {})
            if (not isinstance(defaults, dict) or set(defaults) - {
                    "runner_path", "source_sha256", "environment_sha256", "adapter_sha256"}):
                raise ValueError("topology cannot override scientific binding fields")
            context["profiles"][node_id] = {
                **deepcopy(original), **deepcopy(overrides),
                "binding_defaults": {**original["binding_defaults"], **defaults},
            }
    from robotactile.coordinator import validate_queue

    validate_queue(effective)
    return effective
