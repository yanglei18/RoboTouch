"""Optional post-episode visualization of the local benchmark's own deliveries."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote

from robotouch.benchmark import FAULTS
from robotouch.kernel.contracts import canonical_hash


def _json(data) -> str:
    # Keep model names and other user-supplied labels data even inside <script>.
    return json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")


def _viewer(directory: Path, data: dict) -> Path:
    page = Path(__file__).with_name("replay.html").read_text(encoding="utf-8")
    path = directory / "index.html"
    with path.open("x", encoding="utf-8") as stream:
        stream.write(page.replace("__REPLAY_INDEX__", _json(data)))
    return path


def _events(result):
    # A query can produce an action chunk. Independently sampled tactile records
    # inside an action have neither a query nor a completed action.
    queries = {
        q.observation_index: (i, q.clean_observation_sha256 != q.delivered_observation_sha256)
        for i, q in enumerate(result.inputs, 1)
    }
    actions = {}
    for commit in result.commits:
        for observation, action in zip(commit.delivered_observations, commit.executed_actions, strict=True):
            actions[observation.step_index] = (len(actions) + 1, action.tolist())
    return queries, actions


def _observations(result):
    trace = result.delivery
    queries, actions = _events(result)
    origin = trace.clean_records[0].observation.sensor("left").delivery_time_s
    for raw, sent in zip(trace.clean_records, trace.delivered_records, strict=True):
        clean, delivered = raw.observation, sent.observation
        step = clean.step_index
        query, query_changed = queries.get(step, (None, None))
        action, values = actions.get(step, (None, None))
        slots = ("left", "right")
        physical = {raw.provenance_for(side).physical_source_id: side for side in slots}
        changed = [
            side for side in slots
            if clean.sensor(side) is not delivered.sensor(side)
            and canonical_hash(clean.sensor(side)) != canonical_hash(delivered.sensor(side))
        ]
        frame = {
            "step": step, "t": clean.sensor("left").delivery_time_s - origin,
            "changed": bool(changed), "changed_slots": changed,
            "source": {side: sent.provenance_for(side).source_index for side in slots},
            "route": {side: physical.get(sent.provenance_for(side).physical_source_id, "?")
                      for side in slots},
            "missing": [side for side in slots if not delivered.sensor(side).payload_present],
            "query": query, "query_changed": query_changed, "action": action, "values": values,
        }
        yield clean, delivered, frame


class Recorder:
    """Write at most one group per task without retaining an extra episode in memory."""

    def __init__(self, directory: Path):
        from ._replay_media import encoder

        self.directory = directory
        self.episodes: list[dict] = []
        self.encoder = encoder()
        if not self.encoder:
            print("Recording JPEGs only. Install FFmpeg or imageio-ffmpeg for MP4.", file=sys.stderr)

    def capture(self, row: dict, result) -> None:
        from ._replay_media import make_video, save_frame

        episode = {
            "id": row["episode_id"], "task": row["task"], "seed": row["seed"],
            "condition": row["condition"], "name": FAULTS.get(row["condition"], "Clean"),
            "manifest_sha256": row["manifest_sha256"], "policy_sha256": row["policy_sha256"],
            "reset_sha256": row["reset_sha256"], "delivery_valid": row["delivery_valid"],
            "status": row["status"], "outcome": row["outcome"], "frames": 0,
            "queries": row["queries"], "changed_queries": row["changed_queries"], "video": False,
        }
        self.episodes.append(episode)
        if result.delivery is None:
            episode["error"] = "No finalized observation trace for this episode."
            return

        folder = self.directory / episode["id"]
        title = f"{row['task'][:30]}   /   {row['condition']}   /   Seed {row['seed']}"
        frames = []
        try:
            folder.mkdir()
            for i, (clean, delivered, frame) in enumerate(_observations(result)):
                save_frame(folder / f"{i:06d}.jpg", delivered.vision,
                           {sensor.slot_id: sensor.payload for sensor in clean.tactile},
                           {sensor.slot_id: sensor.payload for sensor in delivered.tactile},
                           frame, title)
                frames.append(frame)
            payload = _json({"id": episode["id"], "frames": frames})
            with (folder / "frames.js").open("x", encoding="utf-8") as stream:
                stream.write(f"window.robotouchFrames = {payload};\n")
            episode["frames"] = len(frames)
            if self.encoder:
                episode["video"] = make_video(folder, frames, self.encoder)
                if not episode["video"]:
                    episode["error"] = "MP4 unavailable for a short or irregular sensor timeline."
        except Exception as error:
            # The preview is an optional side effect, never a scoring gate.
            kind = "Video" if episode["frames"] else "Frame"
            episode["error"] = f"{kind} export failed ({type(error).__name__})."
            print(f"{title} · {episode['error']}", file=sys.stderr)

    def finish(self, config: dict) -> bool:
        if not self.episodes:
            return False
        index = {"mode": config["mode"], "model": config["model"], "episodes": self.episodes}
        try:
            with (self.directory / "episodes.json").open("x", encoding="utf-8") as stream:
                stream.write(_json(index))
            _viewer(self.directory, index)
        except (OSError, ValueError) as error:
            print(f"Could not save replay index ({type(error).__name__}).", file=sys.stderr)
            return False
        return True


def combine_replays(runs: Iterable[str | Path], *, output_dir: str | Path) -> Path:
    """Create a portable viewer referencing trusted local runs by relative path."""
    destination = Path(output_dir).resolve()
    episodes = []
    modes = set()
    for run in runs:
        folder = Path(run).resolve() / "replay"
        path = folder / "episodes.json"
        if not path.is_file():
            raise ValueError(f"No recording in {run}. Use --record on a fresh evaluation.")
        data = json.loads(path.read_text(encoding="utf-8"))
        modes.add(data["mode"])
        relative = Path(os.path.relpath(folder, destination)).as_posix()
        for item in data["episodes"]:
            # The viewer uses this component to load a local script.
            if not re.fullmatch(r"[0-9a-f]{32}", item["id"]):
                raise ValueError("Invalid replay episode ID")
            episodes.append(dict(item, base=quote(relative) + "/", model=data["model"]))
    if not episodes or len(modes) != 1:
        raise ValueError("Choose recorded runs of the same evaluation mode")
    destination.mkdir(parents=True, exist_ok=False)
    return _viewer(destination, {"mode": modes.pop(), "episodes": episodes})
