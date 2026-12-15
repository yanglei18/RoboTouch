"""Serve packaged UI and explicit local evidence sources without an upstream API."""

from __future__ import annotations

import argparse
import copy
import json
import signal
import threading
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .coordinator import CoordinatorSnapshotStore, merge_coordinator_workspaces
from .gpu_file import FileGpuSnapshotStore

WEB_ROOT = Path(__file__).parent / "web"
MEDIA_SUFFIXES = {".json", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm"}


def _read_config(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"configuration must be an object: {path}")
    return value


def _source_path(value: str, config: Path) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError("source path must be a nonempty string")
    path = Path(value).expanduser()
    return (path if path.is_absolute() else config.parent / path).absolute()


class Dashboard:
    def __init__(self, service_config: Path, coordinator_config: Path,
                 history_snapshot: Path | None = None) -> None:
        service = _read_config(service_config)
        sources = _read_config(coordinator_config).get("coordinator_snapshots")
        if not isinstance(sources, list) or not sources:
            raise ValueError("coordinator_snapshots must be a nonempty array")
        self.stores: list[CoordinatorSnapshotStore] = []
        current_models: set[str] = set()
        identities: set[tuple[str, str]] = set()
        for source in sources:
            if not isinstance(source, dict):
                raise ValueError("coordinator source must be an object")
            integration, campaign = source.get("integration"), source.get("campaign_id")
            current = source.get("current", True)
            if (not isinstance(integration, str) or not integration
                    or not isinstance(campaign, str) or not campaign
                    or type(current) is not bool):
                raise ValueError("source requires integration, campaign_id and boolean current")
            if (integration, campaign) in identities or current and integration in current_models:
                raise ValueError("duplicate campaign or multiple current campaigns for one model")
            identities.add((integration, campaign))
            if current:
                current_models.add(integration)
            if source.get("execution_progress") is not None:
                raise ValueError("remote execution_progress is not supported by the file-only dashboard")
            model = source.get("model") or {"n0_twam": "N0-TWAM"}.get(integration, integration)
            self.stores.append(CoordinatorSnapshotStore(
                _source_path(source["path"], coordinator_config),
                integration=integration, model=model,
                workspace_id=source.get("workspace_id", integration.replace("_", "-")),
                campaign_id=campaign, current=current,
                ledger_path=_source_path(source["ledger_path"], coordinator_config)
                if source.get("ledger_path") else None,
                metrics_scope=source.get("metrics_scope", "protocol_task"),
                remote_snapshot_command=source.get("remote_snapshot_command"),
                stale_after_s=source.get("stale_after_s", 30),
                remote_refresh_seconds=source.get("remote_refresh_seconds", 60),
                source_lineage=source.get("source_lineage"),
                continuation_history=[
                    {"path": str(_source_path(item["path"], coordinator_config)),
                     "source_lineage": item["source_lineage"]}
                    for item in source.get("continuation_history", [])
                ],
            ))
        # Historical sources are inserted before the explicitly selected current one.
        self.stores.sort(key=lambda store: store.current)
        self.pinned = service.get("pinned_n0_campaign_id")
        if self.pinned and not any(s.current and s.campaign_id == self.pinned for s in self.stores):
            raise ValueError("pinned campaign must match a current coordinator source")
        self.gpu = FileGpuSnapshotStore(
            _source_path(service["gpu_snapshot_file"], service_config),
            service["gpu_snapshot_campaign_id"], service["gpu_hosts"],
            refresh_seconds=service.get("gpu_refresh_seconds", 30),
        )
        if not any(s.current and s.campaign_id == self.gpu.campaign_id for s in self.stores):
            raise ValueError("GPU campaign must match a current coordinator source")
        self.history = _read_config(history_snapshot) if history_snapshot else {}
        if history_snapshot and not isinstance(self.history.get("model_workspaces"), list):
            raise ValueError("history snapshot must contain model_workspaces")
        self._lock = threading.Lock()

    def close(self) -> None:
        for store in self.stores:
            if store.remote_snapshot is not None:
                store.remote_snapshot.close()

    def _append_history(self, snapshot: dict[str, Any]) -> None:
        configured = {store.campaign_id for store in self.stores}
        for old in self.history.get("model_workspaces", []):
            if not isinstance(old, dict):
                continue
            workspace = next((w for w in snapshot["model_workspaces"]
                              if w["id"] == old.get("id")
                              or w["integration_id"] == old.get("integration_id")), None)
            campaigns = old.get("campaigns") or [old]
            for original in campaigns:
                if not isinstance(original, dict):
                    continue
                campaign_id = original.get("campaign_id") or original.get("id")
                if not campaign_id or campaign_id in configured:
                    continue
                configured.add(campaign_id)
                campaign = copy.deepcopy(original)
                campaign.update(id=campaign_id, campaign_id=campaign_id,
                                stale=True, telemetry_stale=True, status="stale",
                                historical_campaign=True, hosts=[], gpu_sync={},
                                error=None, runtime_sync=None,
                                source="archived_dashboard_snapshot",
                                label=f"Historical archive · {campaign_id}")
                campaign.pop("lifecycle", None)
                campaign.pop("campaigns", None)
                campaign.pop("execution_progress", None)
                campaign.pop("active_condition_progress", None)
                campaign["progress"] = {**campaign.get("progress", {}),
                                        "active_lanes": None, "gpu_capacity": None}
                campaign["issues"] = [*campaign.get("issues", []),
                                      "Static snapshot from before migration. Excluded from the current campaign and live status."]
                campaign["capabilities"] = {**campaign.get("capabilities", {}),
                                            "model_scoped_runtime": False}
                if workspace is None:
                    workspace = dict(campaign, id=old.get("id", campaign_id),
                                     model=old.get("model", campaign_id), campaigns=[],
                                     integration_id=old.get("integration_id", old.get("id")),
                                     default_campaign_id=campaign_id)
                    snapshot["model_workspaces"].append(workspace)
                workspace["campaigns"].append(campaign)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            live = self.gpu.get()
            root = {
                "schema": "robotactile.dashboard-status.v1",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "model_workspaces": [], "hosts": live["hosts"],
                "gpu_sync": {"source": "local_gpu_snapshot_v1", "errors": live["errors"],
                             "refresh_seconds": live["refresh_seconds"], "refreshing": False},
            }
            snapshot = json.loads(merge_coordinator_workspaces(
                json.dumps(root).encode(), tuple(self.stores),
            ))
            workspaces = snapshot["model_workspaces"]
            default = next((w for w in workspaces if w["campaign_id"] == self.pinned), None)
            if default is None:
                default = next((w for w in workspaces if w["id"] == snapshot.get("default_workspace_id")), workspaces[0])
            snapshot["default_workspace_id"] = default["id"]
            self._append_history(snapshot)
            for field in ("campaign_id", "progress", "metrics", "events", "issues", "stale", "error", "manifest_status"):
                snapshot[field] = default[field]
            snapshot["recorded_metrics"] = default.get("recorded_metrics")
            return snapshot


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, dashboard: Dashboard, assets: dict[str, Path], **kwargs: Any) -> None:
        self.dashboard, self.assets = dashboard, assets
        super().__init__(*args, directory=str(WEB_ROOT), **kwargs)

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def list_directory(self, path: str) -> None:
        self.send_error(404, "Directory listing disabled")
        return None

    def _resource(self) -> Path | None:
        path = unquote(urlsplit(self.path).path)
        if "\x00" in path or "\\" in path:
            return None
        parts = path.lstrip("/").split("/")
        if any(part in {".", ".."} for part in parts):
            return None
        root = WEB_ROOT
        if parts[0] in {"input-previews", "fault-samples"}:
            root = self.assets.get(parts.pop(0))
            if root is None:
                return None
            if not parts or Path(parts[-1]).suffix.lower() not in MEDIA_SUFFIXES:
                return None
        elif len(parts) != 1:
            return None
        target = (root / ("/".join(parts) or "index.html")).resolve()
        if not target.is_relative_to(root.resolve()) or not target.is_file():
            return None
        return target

    def translate_path(self, path: str) -> str:
        resource = self._resource()
        return str(resource) if resource else str(WEB_ROOT / ".unavailable")

    def send_head(self) -> Any:
        parsed = urlsplit(self.path)
        if not parsed.path.startswith("/api/"):
            if self._resource() is None:
                self.send_error(404, "Resource not found")
                return None
            return super().send_head()
        if parsed.path not in {"/api/status", "/api/health", "/api/metrics", "/api/events"}:
            self.send_error(404, "Unknown API route")
            return None
        try:
            snapshot = self.dashboard.snapshot()
            selected = snapshot
            campaign = parse_qs(parsed.query).get("campaign_id", [None])[0]
            if campaign:
                selected = next((c for w in snapshot["model_workspaces"] for c in w["campaigns"]
                                 if c["campaign_id"] == campaign), None)
                if selected is None:
                    self.send_error(404, "Unknown campaign")
                    return None
            if parsed.path == "/api/health":
                payload = {"ok": True, "source": "local_coordinator_and_ledger",
                           "campaign_id": snapshot["campaign_id"], "stale": snapshot["stale"],
                           "error": snapshot["error"], "gpu_errors": snapshot["gpu_sync"]["errors"]}
            elif parsed.path in {"/api/metrics", "/api/events"}:
                key = parsed.path.rsplit("/", 1)[-1]
                payload = {"campaign_id": selected["campaign_id"], key: selected[key],
                           "stale": selected["stale"], "error": selected["error"]}
                if key == "metrics":
                    payload["recorded_metrics"] = selected.get("recorded_metrics")
            else:
                payload = snapshot
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.log_error("snapshot unavailable: %s", error)
            self.send_error(503, "Local evidence unavailable")
            return None
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(encoded)
        return None


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--service-config", type=Path, required=True)
    parser.add_argument("--coordinator-config", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8877)
    parser.add_argument("--input-previews-dir", type=Path)
    parser.add_argument("--fault-samples-dir", type=Path)
    parser.add_argument("--history-snapshot", type=Path)


def run(args: argparse.Namespace) -> None:
    dashboard = Dashboard(args.service_config.resolve(), args.coordinator_config.resolve(),
                          args.history_snapshot.expanduser().resolve() if args.history_snapshot else None)
    assets = {}
    for prefix, path in (("input-previews", args.input_previews_dir), ("fault-samples", args.fault_samples_dir)):
        if path is not None:
            path = path.expanduser().resolve()
            if not path.is_dir():
                raise ValueError(f"asset directory does not exist: {path}")
            assets[prefix] = path
    handler = partial(DashboardHandler, dashboard=dashboard, assets=assets)
    previous = None
    if threading.current_thread() is threading.main_thread():
        previous = signal.getsignal(signal.SIGTERM)

        def terminate(_signum, _frame) -> None:
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, terminate)
    try:
        with ThreadingHTTPServer((args.host, args.port), handler) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        dashboard.close()
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    run(parser.parse_args(argv))
