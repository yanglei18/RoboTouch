"""Bounded, campaign-pinned local GPU telemetry; never opens a remote connection."""

from __future__ import annotations

import json
import math
import os
import stat
import time
from datetime import datetime
from pathlib import Path


class FileGpuSnapshotStore:
    def __init__(self, path: Path, campaign_id: str, hosts: list[dict], *, refresh_seconds: float = 30):
        if not path.is_absolute() or not isinstance(campaign_id, str) or not campaign_id:
            raise ValueError("GPU snapshot requires an absolute path and campaign identity")
        self.path, self.campaign_id = path, campaign_id
        self.hosts: dict[str, int] = {}
        for host in hosts:
            name, count = host.get("name"), host.get("expected_gpu_count")
            if (type(name) is not str or not name or name in self.hosts
                    or type(count) is not int or not 1 <= count <= 32):
                raise ValueError("GPU snapshot hosts require unique names and valid counts")
            self.hosts[name] = count
        if not self.hosts:
            raise ValueError("GPU snapshot requires expected hosts")
        if type(refresh_seconds) not in (int, float) or not math.isfinite(refresh_seconds) or not 2 <= refresh_seconds <= 300:
            raise ValueError("GPU refresh seconds must lie in [2, 300]")
        self.refresh_seconds = refresh_seconds

    def start_background(self) -> None:
        pass

    def stop_background(self) -> None:
        pass

    @staticmethod
    def _timestamp(value: object, now: float) -> float:
        if type(value) is not str:
            raise ValueError("GPU timestamp missing")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("GPU timestamp must include timezone")
        timestamp = parsed.timestamp()
        if not math.isfinite(timestamp) or timestamp > now:
            raise ValueError("GPU timestamp is in the future")
        return timestamp

    def _read(self, now: float) -> dict:
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("GPU snapshot is not a regular file")
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("GPU snapshot exceeds size limit")
        value = json.loads(raw)
        if (type(value) is not dict or value.get("schema") != "robotactile.dashboard-gpu-telemetry.v1"
                or value.get("campaign_id") != self.campaign_id):
            raise ValueError("GPU snapshot campaign/schema mismatch")
        self._timestamp(value.get("generated_at"), now)
        rows = value.get("hosts")
        if type(rows) is not list or any(type(row) is not dict for row in rows):
            raise ValueError("GPU snapshot hosts invalid")
        names = [row.get("host") for row in rows]
        if any(type(name) is not str for name in names) or len(names) != len(set(names)) or set(names) != set(self.hosts):
            raise ValueError("GPU snapshot host set mismatch")
        return {row["host"]: row for row in rows}

    def _host(self, row: dict, count: int, now: float) -> dict:
        age_seconds = now - self._timestamp(row.get("sampled_at"), now)
        latest_error = str(row["error"]) if row.get("error") is not None else None
        stale = latest_error is not None or age_seconds > 90
        gpus = row.get("gpus")
        if type(gpus) is not list or len(gpus) != count or any(type(gpu) is not dict for gpu in gpus):
            raise ValueError("GPU count mismatch")
        indices = [gpu.get("index") for gpu in gpus]
        if any(type(index) is not int for index in indices) or set(indices) != set(range(count)):
            raise ValueError("GPU index set mismatch")
        result, uuids = [], set()
        for gpu in sorted(gpus, key=lambda item: item["index"]):
            uuid, name = gpu.get("uuid"), gpu.get("name")
            if type(uuid) is not str or not uuid or uuid in uuids or type(name) is not str or not name:
                raise ValueError("GPU identity invalid")
            uuids.add(uuid)
            item = {key: gpu[key] for key in ("index", "name", "uuid")}
            for key in ("utilization_percent", "memory_used_mib", "memory_total_mib", "compute_process_count", "graphics_process_count"):
                number = gpu.get(key)
                if type(number) not in (int, float) or not math.isfinite(number) or number < 0:
                    raise ValueError("GPU measurement invalid")
                if key.endswith("process_count") and type(number) is not int:
                    raise ValueError("GPU process count invalid")
                item[key] = number
            if item["utilization_percent"] > 100 or item["memory_used_mib"] > item["memory_total_mib"]:
                raise ValueError("GPU measurement out of range")
            result.append(item)
        return {"host": row["host"], "sampled_at": row["sampled_at"],
                "error": latest_error, "latest_error": latest_error,
                "status": "stale" if stale else "current", "stale": stale,
                "age_seconds": age_seconds, "gpus": result,
                **{key: row.get(key) for key in (
                    "received_at", "remote_sampled_at", "clock_basis", "last_attempt_at",
                    "last_failure_at", "consecutive_failures", "retry_after_seconds", "next_attempt_at")}}

    def get(self) -> dict:
        now, rows, error = time.time(), {}, None
        try:
            rows = self._read(now)
        except (OSError, ValueError, TypeError, OverflowError):
            error = "GPU snapshot unavailable or invalid"
        hosts, errors = [], {}
        for name, count in self.hosts.items():
            detail = error
            if detail is None:
                try:
                    host = self._host(rows[name], count, now)
                    hosts.append(host)
                    if host["stale"]:
                        errors[name] = host["error"] or "GPU sample exceeds 90 seconds"
                    continue
                except (ValueError, TypeError, OverflowError) as caught:
                    detail = str(rows[name].get("error") or caught)
            errors[name] = detail
            hosts.append({"host": name, "sampled_at": None, "error": detail,
                          "latest_error": detail, "status": "unavailable", "stale": True,
                          "age_seconds": None, "gpus": [
                {"index": index, "utilization_percent": None, "memory_used_mib": None,
                 "memory_total_mib": None, "compute_process_count": None,
                 "graphics_process_count": None, "assignment_state": "telemetry_unavailable"}
                for index in range(count)]})
        return {"hosts": hosts, "errors": errors, "refresh_seconds": self.refresh_seconds, "refreshing": False}
