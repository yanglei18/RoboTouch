"""Read-only NVML telemetry over independent, monitor-owned SSH channels."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import signal
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from pathlib import Path

from robotactile.artifacts import read_queue_document
from robotactile.operations.fleet_channels import active_fleet
from robotactile.operations.monitor_channel import MonitorChannel
from robotactile.protocol import content_hash


REMOTE = r'''
import sys,json
sys.dont_write_bytecode=True
sys.path[:0]=spec['pythonpath']
from datetime import datetime,timezone
import pynvml as nv
nv.nvmlInit()
try:
 print(json.dumps({'type':'ready','host':spec['node']}),flush=True)
 for line in sys.stdin:
  request=json.loads(line)
  rows=[]
  error=None
  try:
   for lane in spec['lanes']:
    h=nv.nvmlDeviceGetHandleByIndex(lane['gpu'])
    uuid=nv.nvmlDeviceGetUUID(h)
    if isinstance(uuid,bytes):uuid=uuid.decode()
    if uuid!=lane['gpu_uuid']:raise ValueError('frozen GPU UUID mismatch')
    name=nv.nvmlDeviceGetName(h)
    if isinstance(name,bytes):name=name.decode()
    memory=nv.nvmlDeviceGetMemoryInfo(h)
    util=nv.nvmlDeviceGetUtilizationRates(h)
    rows.append({'index':lane['gpu'],'name':name,'uuid':uuid,'utilization_percent':util.gpu,'memory_used_mib':round(memory.used/1048576,1),'memory_total_mib':round(memory.total/1048576,1),'compute_process_count':len(nv.nvmlDeviceGetComputeRunningProcesses(h)),'graphics_process_count':len(nv.nvmlDeviceGetGraphicsRunningProcesses(h))})
  except Exception as exc:
   error=type(exc).__name__+': '+str(exc)[:300]
  print(json.dumps({'request_id':request['request_id'],'host':spec['node'],'sampled_at':datetime.now(timezone.utc).isoformat(),'gpus':rows,'error':error}),flush=True)
finally:nv.nvmlShutdown()
'''


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--batch", type=Path, required=True, help="absolute batch artifact directory")
    parser.add_argument("--fleet", type=Path, help="explicit read-only fleet mirror after central migration")
    parser.add_argument("--interval", type=float, default=30, help="per-host sampling interval in seconds")
    parser.add_argument("--timeout", type=float, default=120, help="per-host sample reply timeout after connection")
    parser.add_argument("--connect-timeout", type=float, default=300, help="per-host SSH login/ready timeout in seconds")
    parser.add_argument("--once", action="store_true")


def validate_sample(row: dict, name: str, lanes: list[dict]) -> None:
    expected = {lane["gpu"]: lane["gpu_uuid"] for lane in lanes}
    if (row.get("host") != name or row.get("error") is not None
            or len(row.get("gpus", [])) != len(expected)
            or {gpu["index"]: gpu["uuid"] for gpu in row["gpus"]} != expected):
        raise ValueError("GPU response identity/count/UUID mismatch")


def collect_host(batch: Path, fleet: dict, node: dict, timeout: float,
                 connect_timeout: float, stop: threading.Event,
                 channels: dict[str, tuple[str, MonitorChannel]]) -> dict:
    """One bounded read; a slow host never occupies another host's poller."""
    name = node["plan"]["node_id"]
    runtime = json.loads((batch / "nodes" / name / "runtime.json").read_bytes())
    spec = {
        "node": name,
        "pythonpath": [*node["pythonpath"], *runtime["probe"]["pythonpath"]],
        "lanes": fleet["queue"]["nodes"][name]["lanes"],
    }
    program = "spec=" + repr(spec) + "\n" + REMOTE
    identity = json.dumps([node["ssh"], node["python"], program], sort_keys=True)
    previous = channels.get(name)
    if previous is None or previous[0] != identity:
        if previous is not None:
            previous[1].close()
        channels[name] = (identity, MonitorChannel(
            node, program, connect_timeout=connect_timeout, stop=stop,
        ))
    row, started_at = channels[name][1].request(timeout)
    if row.get("error") is not None:
        raise ValueError("NVML sample failed: " + str(row["error"])[:300])
    validate_sample(row, name, spec["lanes"])
    row["remote_sampled_at"] = row["sampled_at"]
    row["sampled_at"] = started_at
    row["received_at"] = timestamp()
    row["clock_basis"] = "local_sample_request_start_after_ssh_ready"
    row["transport"] = "monitor_owned_persistent_ssh"
    return row


def run(args: argparse.Namespace) -> int:
    if not args.batch.is_absolute():
        raise ValueError("--batch must be an absolute path")
    if (not math.isfinite(args.interval) or args.interval <= 0
            or not math.isfinite(args.timeout) or args.timeout <= 0
            or not math.isfinite(args.connect_timeout) or args.connect_timeout <= 0):
        raise ValueError("interval, sample timeout and connect timeout must be finite positive numbers")
    batch = args.batch.resolve(strict=True)
    manifest = json.loads((batch / "manifest.json").read_bytes())
    def load_fleet() -> tuple[Path, str, dict]:
        declared = getattr(args, "fleet", None)
        if declared is None:
            return active_fleet(batch, manifest["queue_sha256"])
        if (not declared.is_absolute() or declared.is_symlink()
                or not declared.resolve().is_relative_to(batch)):
            raise ValueError("monitor fleet must be an absolute file inside this batch")
        value = read_queue_document(declared)
        names = [node["plan"]["node_id"] for node in value["nodes"]]
        if (content_hash(value["queue"]) != manifest["queue_sha256"]
                or not names or len(names) != len(set(names))
                or not set(names) <= set(value["queue"]["nodes"])):
            raise ValueError("monitor fleet differs from the frozen queue")
        return declared, hashlib.sha256(declared.read_bytes()).hexdigest(), value

    fleet_path, fleet_pin, fleet = load_fleet()
    dashboard = batch / "dashboard"
    if dashboard.is_symlink():
        raise ValueError("dashboard output must not follow a symlink")
    dashboard.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(dashboard / "gpu-collector.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    stop = threading.Event()
    handlers = {}
    hosts: dict[str, dict] = {}
    channels: dict[str, tuple[str, MonitorChannel]] = {}
    target = dashboard / "gpu-telemetry.json"

    def publish() -> None:
        snapshot = {
            "schema": "robotactile.dashboard-gpu-telemetry.v1",
            "campaign_id": batch.name,
            "generated_at": timestamp(),
            "hosts": [hosts[key] for key in sorted(hosts)],
            "refresh_seconds": args.interval,
            "collection_mode": "independent_hosts",
            "timeout_seconds": args.timeout,
            "connect_timeout_seconds": args.connect_timeout,
            "transport": "monitor_owned_persistent_ssh",
            "backoff_max_seconds": max(args.interval, 300),
            "fleet_file_sha256": fleet_pin,
            "active_fleet_path": str(fleet_path),
            "remote_mutations": 0,
            "evidence": "NVML telemetry only; not batch ownership or rollout success",
        }
        temporary = target.with_suffix(".tmp")
        if target.is_symlink() or temporary.is_symlink():
            raise ValueError("telemetry output must not follow symlinks")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(json.dumps(snapshot, allow_nan=False) + "\n")
        temporary.replace(target)

    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for signum in (signal.SIGTERM, signal.SIGINT):
            handlers[signum] = signal.signal(signum, lambda *_: stop.set())
        for node in fleet["nodes"]:
            name = node["plan"]["node_id"]
            hosts[name] = {"host": name, "sampled_at": None, "gpus": [],
                           "error": "waiting for first GPU sample"}
        # A monitor restart must not erase the last successful measurements.
        try:
            fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as stream:
                saved = json.loads(stream.read(1024 * 1024 + 1))
            if (saved.get("schema") == "robotactile.dashboard-gpu-telemetry.v1"
                    and saved.get("campaign_id") == batch.name):
                for row in saved["hosts"]:
                    name = row["host"]
                    if name in hosts and row.get("sampled_at"):
                        validate_sample(dict(row, error=None), name,
                                        fleet["queue"]["nodes"][name]["lanes"])
                        hosts[name] = row
        except (OSError, ValueError, TypeError, KeyError):
            pass
        publish()
        due = dict.fromkeys(hosts, 0.0)
        failures = dict.fromkeys(hosts, 0)
        pending: dict[str, tuple[Future[dict], str, str, float]] = {}
        completed: set[str] = set()
        refresh_at, fleet_ready = time.monotonic() + args.interval, True

        def record(name: str, row: dict | None, detail: str | None,
                   started_at: str, started: float) -> None:
            if detail is None:
                assert row is not None
                failures[name] = 0
                hosts[name] = row
                delay = max(1.0, args.interval - (time.monotonic() - started))
            else:
                failures[name] += 1
                delay = min(args.interval * 2 ** min(failures[name] - 1, 10),
                            max(args.interval, 300))
                hosts[name] = {**hosts[name], "error": detail, "last_failure_at": timestamp()}
            hosts[name].update(
                last_attempt_at=started_at, consecutive_failures=failures[name],
                retry_after_seconds=delay,
                next_attempt_at=(datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(),
            )
            due[name] = time.monotonic() + delay
            publish()
            print(json.dumps({"host": name, "sampled_at": hosts[name]["sampled_at"],
                              "error": detail, "retry_after_seconds": delay,
                              "campaign_id": batch.name}), flush=True)

        # One outstanding read per host, one writer for the atomic snapshot.
        # Each host reuses its own read-only SSH process, never a fleet master.
        with ThreadPoolExecutor(max_workers=len(hosts), thread_name_prefix="gpu-collect") as pool:
            while not stop.is_set():
                now = time.monotonic()
                if now >= refresh_at:
                    try:
                        previous_pin = fleet_pin
                        fleet_path, fleet_pin, fleet = load_fleet()
                        fleet_ready = True
                        if fleet_pin != previous_pin:
                            for name in hosts:
                                hosts[name] = {**hosts[name], "error": "waiting for current fleet sample"}
                                due[name], failures[name] = now, 0
                            publish()
                    except Exception as exc:
                        fleet_ready = False
                        detail = type(exc).__name__ + ": " + str(exc)[:300]
                        for name in hosts:
                            record(name, None, detail, timestamp(), now)
                        if args.once:
                            return 1
                    refresh_at = time.monotonic() + args.interval
                for name, (future, pin, started_at, started) in list(pending.items()):
                    if not future.done():
                        continue
                    del pending[name]
                    if pin != fleet_pin or not fleet_ready:
                        due[name] = now
                        continue
                    try:
                        row, detail = future.result(), None
                    except TimeoutError as exc:
                        row, detail = None, str(exc)
                    except Exception as exc:
                        row, detail = None, type(exc).__name__ + ": " + str(exc)[:300]
                    record(name, row, detail, started_at, started)
                    completed.add(name)
                if args.once and len(completed) == len(hosts):
                    return int(any(host["error"] is not None for host in hosts.values()))
                if fleet_ready:
                    for node in fleet["nodes"]:
                        name = node["plan"]["node_id"]
                        if (name not in pending and now >= due[name]
                                and not (args.once and name in completed)):
                            pending[name] = (pool.submit(collect_host, batch, fleet, node, args.timeout,
                                                        args.connect_timeout, stop, channels),
                                             fleet_pin, timestamp(), time.monotonic())
                if pending:
                    wait([item[0] for item in pending.values()], timeout=1, return_when=FIRST_COMPLETED)
                else:
                    stop.wait(1)
        return 0
    finally:
        stop.set()
        for _, channel in channels.values():
            channel.close()
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
        os.close(lock)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
