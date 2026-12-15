"""Read-only local dashboard for the same campaign/controller snapshots."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from robotactile.artifacts import read_json
from robotactile.batch_records import source_freshness

_PAGE = """<!doctype html><meta charset=utf-8><title>RoboTactile batch</title>
<style>body{font:16px system-ui;max-width:1300px;margin:24px auto;background:#fafafa}section{background:white;padding:16px;margin:12px 0;border:1px solid #ddd}table{border-collapse:collapse;width:100%}td,th{padding:8px;text-align:left;border-bottom:1px solid #ddd}.stale{color:#a65e10}pre{white-space:pre-wrap}small{color:#666}</style>
<h1>RoboTactile batch</h1><p id=warning class=stale></p><div id=app>Loading recorded snapshots…</div>
<script>
const esc=x=>String(x??'unknown').replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',"'":'&#39;'}[c]));
const diagnostic=(label,value)=>`<details><summary>${esc(label)}</summary><pre>${esc(JSON.stringify(value??null,null,2).slice(0,12000))}</pre></details>`;
function recovery(batch) {
  let out='';
  if(batch?.terminal===true) {
    out=`<p>${batch.successful===true
      ?'All planned groups accepted'
      :'No schedulable work with unresolved or blocked results; this is not successful completion'}</p>`;
  }
  const rows=Object.entries(batch?.recovery_blockers??{});
  if(rows.length) {
    out+='<h3>Recovery unavailable</h3><table><tr><th>Attempt</th><th>Reason</th></tr>';
    for(const [attempt,reason] of rows.slice(0,200)) {
      out+=`<tr><td>${esc(attempt)}</td><td>${esc(reason)}</td></tr>`;
    }
    out+='</table>';
    if(rows.length>200) out+=`<small>${rows.length-200} more reasons in the recorded snapshot</small>`;
  }
  return out;
}

function deviceRow(device,attempts) {
  const observation=device.observation??{};
  const attempt=attempts.find(item=>item.binding_sha256===device.current);
  const age=observation.observed_at_unix
    ?Math.max(0,Math.round(Date.now()/1000-observation.observed_at_unix)):null;
  return `<tr>
    <td>${esc(device.uuid)}</td><td>${esc(device.admission)}</td>
    <td class=${age===null||age>30?'stale':''}>
      ${esc(observation.occupancy)} / ${esc(observation.health)} ·
      ${age===null?'unavailable':age+'s ago'} ·
      ${observation.binding_sha256===device.current?'same binding':'prior binding'}
    </td>
    <td>${esc(attempt?.execution_state)} · ${esc(attempt?.last_stage)} · ${esc(attempt?.failure?.code)}</td>
  </tr>`;
}

function nodeSection(name,node) {
  const sn=node.snapshot;
  let out=`<section><h2>${esc(name)} · ${esc(node.availability)}</h2>
    <small>age ${node.age_s===null?'unknown':Math.round(node.age_s)+'s'} ·
    controller ${esc(sn?.controller?.state)}</small>`;
  if(sn) {
    out+='<table><tr><th>GPU</th><th>Admission</th><th>Last OS check (not live utilization)</th><th>Stage / outcome</th></tr>';
    for(const device of sn.node?.devices??[]) {
      out+=deviceRow(device,sn.attempts??[]);
    }
    out+=`</table><pre>${esc(JSON.stringify(sn.batch.group_states))}</pre>
      <h3>Recorded control diagnostics</h3>
      ${recovery(sn.batch)}
      ${diagnostic('Control transport',sn.control_transport)}
      ${diagnostic('Local supervision',sn.node?.local_supervision)}
      ${diagnostic('Publication',sn.publication)}`;
  }
  return out+'</section>';
}

function render(view) {
  const s=view.snapshot;
  let out=`<section><h2>${esc(s.lineage)}</h2>
    <p class=${view.availability==='current'?'':'stale'}>
      ${esc(view.availability)} · source ${new Date(view.source_timestamp*1000).toISOString()} ·
      age ${Math.round(view.age_s)}s
    </p>
    <p>Accepted ${esc(s.batch.accepted_groups)}/${esc(s.batch.planned_groups)} ·
      historical excluded ${esc(s.historical_excluded)} · formal results added ${esc(s.formal_results_added)}</p>
    <pre>${esc(JSON.stringify(s.batch.group_states))}</pre>
    ${recovery(s.batch)}</section>`;
  for(const [name,node] of Object.entries(s.nodes)) {
    out+=nodeSection(name,node);
  }
  return out;
}

async function tick() {
  try {
    const response=await fetch('/api/status',{cache:'no-store'});
    if(!response.ok) throw Error(response.status);
    const view=await response.json();
    warning.textContent='';
    if(!view.snapshot) {
      app.textContent='Source unavailable — no progress is inferred';
      return;
    }
    app.innerHTML=render(view);
  } catch(error) {
    warning.textContent='Refresh unavailable; prior facts retained';
  } finally {
    setTimeout(tick,2000);
  }
}
tick();
</script>"""


def monitor_view(snapshot: dict | None, *, now=None) -> dict:
    """One presentation adapter for coordinator and SSH fleet snapshots."""
    if snapshot is not None and (
        not isinstance(snapshot, dict)
        or not isinstance(snapshot.get("batch"), dict)
        or not isinstance(snapshot.get("nodes"), dict)
    ):
        raise ValueError("monitor source needs a batch and node snapshots")
    if snapshot is not None and snapshot.get("schema") == "robotactile.fleet-status.v1":
        nodes = {}
        for name, row in snapshot["nodes"].items():
            state = row.get("state")
            view = (
                source_freshness(state, now=now)
                if state and "observed_at_unix" in state
                else source_freshness(None, now=now)
            )
            if row["status"] != "observed" and view["snapshot"] is not None:
                view["availability"] = "stale"
            nodes[name] = view
        snapshot = {
            **snapshot,
            "nodes": nodes,
            "historical_excluded": None,  # Fleet transport does not infer exclusions.
            "batch": {
                **snapshot["batch"],
                "accepted_groups": snapshot["batch"]["accepted_groups_observed"],
            },
        }
    return source_freshness(snapshot, now=now)


def monitor_server(status_path: Path, *, port=8765):
    """No model import, launch, protocol mutation or result inference from VRAM."""
    path = Path(status_path)
    retained = None
    lock = threading.Lock()

    def current_view():
        nonlocal retained
        with lock:
            try:
                snapshot = read_json(path)
                view = monitor_view(snapshot)
                retained = snapshot
                return view
            except (OSError, ValueError, KeyError, TypeError):
                view = monitor_view(retained)
                view["availability"] = "stale" if retained else "unavailable"
                view["reason"] = "source_read_unavailable"
                return view

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                body, kind = _PAGE.encode(), "text/html; charset=utf-8"
            elif self.path == "/api/status":
                body, kind = (
                    json.dumps(current_view()).encode(),
                    "application/json",
                )
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
