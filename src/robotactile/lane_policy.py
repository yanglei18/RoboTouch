"""Optional queue-bound infrastructure placement; never changes science."""

import os
import stat
from pathlib import Path

from robotactile.artifacts import read_json
from robotactile.protocol import content_hash


class LanePolicy:
    def __init__(self, nodes=None):
        self.nodes = nodes or {}

    def slots(self, node_id):
        return self.nodes.get(node_id, {}).get("slots_per_gpu", 1)

    def allows(self, node_id, gpu, slot=0):
        if type(slot) is not int or not 0 <= slot < self.slots(node_id):
            return False
        node = self.nodes.get(node_id)
        return node is None or gpu in node["allowed_gpus"]

    def independent(self, node_id):
        return self.nodes.get(node_id, {}).get("slot_mode") == "independent_v1"

    def shares_busy(self, node_id, gpu):
        return gpu in self.nodes.get(node_id, {}).get("shared_busy_gpus", [])


def load_lane_policy(plan, *, execution_plan=None):
    """Read ROBOTACTILE_LANE_POLICY once; absent policy preserves one slot."""
    source = os.environ.get("ROBOTACTILE_LANE_POLICY")
    if not source:
        return LanePolicy()
    path = Path(source)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
        raise ValueError("lane policy must be a protected regular JSON file")
    data = read_json(path)
    nodes = (execution_plan if execution_plan is not None else plan)["nodes"]
    if (
        set(data) != {"schema", "queue_sha256", "nodes"}
        or data["schema"] != "robotactile.lane-policy.v1"
        or data["queue_sha256"] != content_hash(plan)
        or not isinstance(data["nodes"], dict)
    ):
        raise ValueError("lane policy must bind the original queue")
    for node_id, node in data["nodes"].items():
        if (
            node_id not in nodes
            or not isinstance(node, dict)
            or not {"allowed_gpus", "slots_per_gpu"} <= set(node)
            or set(node) - {"allowed_gpus", "slots_per_gpu", "slot_mode", "shared_busy_gpus"}
            or type(node["slots_per_gpu"]) is not int
            or node["slots_per_gpu"] not in (1, 2)
            or not isinstance(node["allowed_gpus"], list)
            or any(type(gpu) is not int for gpu in node["allowed_gpus"])
            or len(set(node["allowed_gpus"])) != len(node["allowed_gpus"])
            or not set(node["allowed_gpus"]) <= {
                lane["gpu"] for lane in nodes[node_id]["lanes"]
            }
        ):
            raise ValueError("lane policy requires explicit original GPUs and 1 or 2 slots")
        if "slot_mode" in node or "shared_busy_gpus" in node:
            if (node.get("slot_mode") != "independent_v1"
                    or node["slots_per_gpu"] != 2
                    or not isinstance(node.get("shared_busy_gpus"), list)
                    or any(type(gpu) is not int for gpu in node["shared_busy_gpus"])
                    or len(set(node["shared_busy_gpus"])) != len(node["shared_busy_gpus"])
                    or not set(node["shared_busy_gpus"]) <= set(node["allowed_gpus"])):
                raise ValueError("independent slots require explicit shared GPU authorization")
    return LanePolicy(data["nodes"])
