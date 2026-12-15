"""Read-only remote summary export and demand-driven local monitor refresh."""

from __future__ import annotations

import argparse
import base64
import gzip
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import time


_COMPRESSED_LIMIT = 8 * 1024 * 1024
_SUMMARY_SESSION = r'''
import base64,json,subprocess,sys,tempfile
print(json.dumps({'type':'ready','host':spec['host']}),flush=True)
for line in sys.stdin:
    request=json.loads(line)
    reply={'request_id':request['request_id'],'host':spec['host']}
    try:
        with tempfile.TemporaryFile() as output:
            result=subprocess.run(['/bin/sh','-c',spec['export']],stdin=subprocess.DEVNULL,
                                  stdout=output,stderr=subprocess.DEVNULL,timeout=180)
            reply['exit_code']=result.returncode
            if result.returncode == 0:
                output.seek(0)
                compressed=output.read(8*1024*1024+1)
                if len(compressed)>8*1024*1024:
                    raise ValueError('remote compressed summary exceeds 8 MiB')
                reply['gzip_base64']=base64.b64encode(compressed).decode('ascii')
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        reply['error']=type(error).__name__
    print(json.dumps(reply,separators=(',',':')),flush=True)
'''


class SnapshotPull:
    """One bounded pull per refresh interval; retain the last successful JSON."""

    def __init__(self, path: Path, campaign_id: str, command: list[str], *,
                 refresh_seconds: float = 60) -> None:
        if not isinstance(command, list) or not command or any(not isinstance(x, str) or not x for x in command):
            raise ValueError("remote_snapshot_command must be a nonempty argv list")
        self.path, self.campaign_id, self.command = path, campaign_id, command
        if not 0 < refresh_seconds < float("inf"):
            raise ValueError("remote refresh interval must be finite and positive")
        self.refresh_seconds = refresh_seconds
        self.error: str | None = "remote summary has not been refreshed in this monitor session"
        self.next_refresh = 0.0
        self.worker: threading.Thread | None = None
        self.stop = threading.Event()
        self.failures = 0
        self.channel = None
        if Path(command[0]).name == "ssh":
            from robotactile.operations.monitor_channel import MonitorChannel

            if len(command) < 3:
                raise ValueError("SSH summary command requires a destination and remote export")
            spec = {"host": campaign_id, "export": command[-1]}
            program = "spec=" + repr(spec) + "\n" + _SUMMARY_SESSION
            # Keep the original destination, credentials and trusted export.
            # This connection belongs only to this mirror, never to the fleet.
            options: list[str] = []
            index = 1
            while index < len(command) - 2:
                item = command[index]
                if item == "-S":
                    index += 2
                    continue
                if item.startswith("-S"):
                    index += 1
                    continue
                if item == "-o" and index + 1 < len(command) - 2:
                    key = command[index + 1].split("=", 1)[0].lower()
                    if key in {"controlmaster", "controlpersist", "controlpath"}:
                        index += 2
                        continue
                    options.extend(command[index:index + 2])
                    index += 2
                    continue
                options.append(item)
                index += 1
            persistent = [
                command[0], "-o", "ControlMaster=no", "-o", "ControlPersist=no", "-S", "none",
                *options, command[-2], shlex.join(["python3", "-u", "-B", "-c", program]),
            ]
            self.channel = MonitorChannel(
                {"plan": {"node_id": campaign_id}}, "", connect_timeout=180,
                stop=self.stop, command=persistent,
                max_reply_bytes=4 * ((_COMPRESSED_LIMIT + 2) // 3) + 4096,
            )

    def refresh(self) -> str | None:
        if self.stop.is_set():
            return self.error
        if (self.worker is None or not self.worker.is_alive()) and time.monotonic() >= self.next_refresh:
            self.next_refresh = time.monotonic() + self.refresh_seconds
            self.worker = threading.Thread(target=self._pull, daemon=True)
            self.worker.start()
        return self.error

    def close(self) -> None:
        self.stop.set()
        if self.worker is not None:
            self.worker.join(timeout=2)
        if self.channel is not None and (self.worker is None or not self.worker.is_alive()):
            self.channel.close()

    def _pull(self) -> None:
        temporary = None
        try:
            if self.channel is not None:
                reply, _ = self.channel.request(180)
                if reply.get("error"):
                    raise ValueError("remote summary export is unavailable")
                if reply.get("exit_code") != 0:
                    raise subprocess.CalledProcessError(reply.get("exit_code", -1), "read-only summary export")
                encoded = reply.get("gzip_base64")
                if not isinstance(encoded, str):
                    raise ValueError("remote summary payload is missing")
                compressed = base64.b64decode(encoded, validate=True)
            else:
                with tempfile.TemporaryFile() as output:
                    subprocess.run(self.command, stdout=output, stderr=subprocess.DEVNULL,
                                   timeout=180, check=True)
                    output.seek(0)
                    compressed = output.read(_COMPRESSED_LIMIT + 1)
            if len(compressed) > _COMPRESSED_LIMIT:
                raise ValueError("remote compressed summary exceeds 8 MiB")
            with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
                raw = stream.read(64 * 1024 * 1024 + 1)
            if len(raw) > 64 * 1024 * 1024:
                raise ValueError("remote summary exceeds 64 MiB")
            value = json.loads(raw)
            if (not isinstance(value, dict) or value.get("schema") != "robotactile.campaign-status.v1"
                    or value.get("lineage") != self.campaign_id
                    or not isinstance(value.get("dashboard_recorded_metrics"), dict)
                    or not isinstance(value.get("cohort"), dict)):
                raise ValueError("remote summary campaign/schema/metrics mismatch")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".monitor-", dir=self.path.parent)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            temporary = None
            self.error = None
            self.failures = 0
        except (OSError, ValueError, EOFError, subprocess.SubprocessError) as error:
            # Do not persist argv/stderr: SSH configuration may contain secrets.
            self.error = f"remote summary refresh failed ({type(error).__name__}); retaining last successful snapshot"
            self.failures += 1
        finally:
            delay = min(self.refresh_seconds * 2 ** min(max(0, self.failures - 1), 10),
                        max(self.refresh_seconds, 300))
            self.next_refresh = time.monotonic() + delay
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export read-only coordinator status and recorded metrics to stdout")
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--campaign-id", required=True)
    parser.add_argument("--integration", default="n0_twam")
    parser.add_argument("--model", default="N0-TWAM")
    args = parser.parse_args(argv)
    from .coordinator import CoordinatorSnapshotStore

    store = CoordinatorSnapshotStore(args.status, integration=args.integration,
                                     model=args.model, workspace_id=args.integration,
                                     campaign_id=args.campaign_id, ledger_path=args.ledger,
                                     metrics_scope="frozen_cohort_task")
    workspace = store.workspace({"hosts": [], "gpu_sync": {}})
    if (store._last is None or workspace.get("error")
            or workspace.get("recorded_metrics", {}).get("state") != "current"):
        raise RuntimeError("coordinator summary is unavailable")
    snapshot = dict(store._last)
    snapshot["dashboard_recorded_metrics"] = workspace["recorded_metrics"]
    snapshot["dashboard_failure_diagnostics"] = workspace["failure_diagnostics"]
    sys.stdout.buffer.write(gzip.compress(json.dumps(snapshot, separators=(",", ":")).encode(), mtime=0))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
