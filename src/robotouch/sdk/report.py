"""Export one local policy run without registering or accepting episodes."""

from __future__ import annotations

import csv
import json
import shutil
from collections import Counter, defaultdict
from dataclasses import dataclass
from html import escape
from pathlib import Path

from robotouch.benchmark import FAULTS, Comparison, summarize, worst
from robotouch.protocol import MODEL_TERMINALS

_CONDITIONS = ("Clean", *FAULTS)
_FIELDS = ("task", "seed", "condition", "status", "outcome", "error")
_MODES = {"synthetic", "frozen_local", "custom"}
_FILES = ("summary.json", "config.json", "per_seed.csv", "per_task.csv", "per_fault.csv", "report.html")
_REPLAY_LINK = '<p><a href="replay/index.html">Watch the first seed of each task →</a></p>'


@dataclass(frozen=True)
class Results:
    """Read or copy the six offline reports from a local run, without re-evaluation."""

    directory: Path

    @classmethod
    def load(cls, directory: str | Path) -> Results:
        root = Path(directory).resolve()
        missing = [f for f in _FILES if not (root / f).is_file() or (root / f).is_symlink()]
        if len(missing) == len(_FILES) and (root / "progress.jsonl").is_file():
            raise ValueError(
                f"No exported reports yet in {root}. If the run was interrupted, "
                "use the original evaluate command with --resume after the process exits."
            )
        if missing:
            raise ValueError(f"Incomplete local report at {root}. Missing regular files: {', '.join(missing)}")
        obj = cls(root)
        obj.summary()
        return obj

    @property
    def report_path(self) -> Path:
        return self.directory / "report.html"

    @property
    def replay_path(self) -> Path | None:
        """Return the optional frame viewer for a recorded run."""
        path = self.directory / "replay" / "index.html"
        return path if path.is_file() else None

    def summary(self) -> dict:
        data = json.loads((self.directory / "summary.json").read_text(encoding="utf-8"))
        if (
            not isinstance(data, dict)
            or data.get("mode") not in _MODES
            or not {"model", "overall", "tasks", "faults", "exclusions"}.issubset(data)
            or not isinstance(data.get("coverage"), dict)
            or not {"groups", "included_groups"}.issubset(data["coverage"])
        ):
            raise ValueError("Expected a local RoboTouch summary")
        return data

    def export(self, destination: str | Path) -> Path:
        """Copy only the six reports, excluding recordings and checkpoints."""
        target = Path(destination).resolve()
        source = Results.load(self.directory)
        target.mkdir(parents=True, exist_ok=False)
        for name in _FILES:
            with (source.directory / name).open("rb") as inp, (target / name).open("xb") as out:
                if name == "report.html":
                    out.write(inp.read().replace(_REPLAY_LINK.encode(), b"", 1))
                else:
                    shutil.copyfileobj(inp, out)
        return target


def _issues(group: list[dict], model: str) -> list[str]:
    occurrences = Counter(row["condition"] for row in group)
    problems = [f"missing:{c}" for c in _CONDITIONS if c not in occurrences]
    for condition, n in occurrences.items():
        if n > 1:
            problems.append(f"duplicate:{condition}")
        if condition not in _CONDITIONS:
            problems.append(f"unknown:{condition}")
    for row in group:
        if row["status"] != "ok" or row["outcome"] not in MODEL_TERMINALS:
            problems.append(f"{row['condition']}:{row['status']}:{row['outcome']}")
        elif row.get("model", model) != model:
            problems.append(f"{row['condition']}:model_mismatch")
    return problems


def _matched(rows: list[dict], config: dict):
    planned = {
        (task, seed)
        for task, spec in config["tasks"].items()
        for seed in spec["seeds"]
    }
    groups = defaultdict(list)
    for row in rows:
        groups[row["task"], row["seed"]].append(row)

    counts = {}
    exclusions = []
    coverage = {}
    for task, spec in config["tasks"].items():
        seeds = spec["seeds"]
        if len(set(seeds)) != len(seeds):
            raise ValueError(f"duplicate planned seeds for {task}")
        hits = Counter()
        n = 0
        for seed in seeds:
            group = groups.get((task, seed), [])
            issues = _issues(group, config["model"])
            if issues:
                exclusions.append({"task": task, "seed": seed, "reasons": issues})
                continue
            n += 1
            hits.update(r["condition"] for r in group if r["outcome"] == "success")
        coverage[task] = {"groups": len(seeds), "included_groups": n}
        if n:
            counts[task] = {c: (hits[c], n) for c in _CONDITIONS}
    included = sum(item["included_groups"] for item in coverage.values())
    unexpected = groups.keys() - planned
    for task, seed in sorted(unexpected):
        exclusions.append({"task": task, "seed": seed, "reasons": ["outside_plan"]})
    return counts, exclusions, {
        "rows": len(rows),
        "groups": len(planned),
        "included_groups": included,
        "excluded_groups": len(planned) - included,
        "unexpected_groups": len(unexpected),
        "per_task": coverage,
        "omitted_tasks": [t for t in coverage if t not in counts],
    }


def _pct(value):
    return float(value) if value is not None else None


def _metrics(row: Comparison | None) -> dict:
    return {
        "clean_pct": _pct(row.clean if row else None),
        "faulty_pct": _pct(row.faulty if row else None),
        "drop_pct": _pct(row.drop if row else None),
    }


def _summary(rows: list[dict], config: dict) -> dict:
    counts, exclusions, coverage = _matched(rows, config)
    result = summarize(counts) if counts else None
    overall = _metrics(result.overall if result else None)
    overall["mrd_pct"] = overall.pop("drop_pct")
    for name, comparisons in (
        ("fault", result.faults if result else {}),
        ("task", result.tasks if result else {}),
    ):
        peak, keys = worst(comparisons)
        overall[f"{name}_wrd_pct"] = _pct(peak)
        overall[f"worst_{name}s"] = list(keys)

    tasks = {}
    for task in config["tasks"]:
        matched = task in counts
        cells = {}
        for condition in _CONDITIONS:
            hits, n = counts.get(task, {}).get(condition, (0, 0))
            cells[condition] = {
                "successes": hits,
                "n": n,
                "rate_pct": _pct(result.rates[task][condition]) if matched else None,
                "drop_pct": _pct(result.cell(task, condition).drop)
                if matched and condition != "Clean" else None,
            }
        tasks[task] = {
            **_metrics(result.tasks[task] if matched else None),
            "conditions": cells,
        }
    return {
        "mode": config["mode"],
        "model": config["model"],
        "coverage": coverage,
        "exclusions": exclusions,
        "overall": overall,
        "tasks": tasks,
        "faults": {f: _metrics(result.faults[f] if result else None) for f in FAULTS},
        "dimensions": {k: _metrics(v) for k, v in result.dimensions.items()}
        if result else {},
    }


def _label(value):
    return "—" if value is None else f"{value:.2f}%"


def _heat(value):
    if value is None:
        return "<td>—</td>"
    rgb = "214,65,36" if value >= 0 else "0,144,134"
    alpha = min(abs(value), 100) / 200
    return f'<td style="background:rgba({rgb},{alpha})">{_label(value)}</td>'


def _html(summary: dict, rows: list[dict], *, replay_ready: bool = False) -> str:
    coverage = summary["coverage"]
    overall = summary["overall"]
    omitted = ", ".join(coverage["omitted_tasks"]) or "none"
    mode = {"synthetic": "Synthetic demo", "frozen_local": "Frozen local", "custom": "Custom"}
    if summary["mode"] == "frozen_local" and coverage["groups"] == 1 and rows:
        mode["frozen_local"] = f"Single-seed check · seed {escape(str(rows[0]['seed']))}"
    worst_faults = ", ".join(f"{f} · {FAULTS[f]}" for f in overall["worst_faults"])
    if not coverage["included_groups"]:
        finding = "No matched task–seed groups. Success rates and relative drops are undefined."
    elif not worst_faults:
        finding = "Worst fault is undefined because no fault has a defined relative drop."
    else:
        finding = (f"Worst fault by relative drop · <strong>{escape(worst_faults)}</strong> "
                   f"({_label(overall['fault_wrd_pct'])})")
    parts = [
        """<!doctype html><html lang="en"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>RoboTouch local results</title>
        <style>
        body{font:16px/1.5 system-ui;color:#172d40;max-width:1120px;margin:auto;padding:3vw;
             font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
        h1,h2{line-height:1.2;margin-bottom:.4rem}h2{margin-top:2rem;font-size:1.3rem}
        p{margin:.5rem 0 1rem}a{color:#076568}
        dl{display:grid;grid-template-columns:repeat(4,1fr);gap:2px;background:#dce8eb}
        dl div{background:#eff6f7;padding:.8rem}dd{margin:0;font-size:1.5rem;font-weight:650}
        @media(max-width:720px){dl{grid-template-columns:repeat(2,1fr)}h1{font-size:1.5rem}}
        section{overflow:auto}table{border-collapse:collapse;width:100%;font-size:.9rem;
                                    overflow-wrap:normal}
        th,td{padding:.6em;border-bottom:1px solid #dce4ea;text-align:right}
        tr:first-child th{background:#eff3f6;white-space:nowrap}
        tr>:first-child{text-align:left;position:sticky;left:0;background:white;
                        max-width:40vw;overflow-wrap:anywhere}
        section:last-of-type td:nth-child(5){text-align:left;min-width:9rem;overflow-wrap:anywhere}
        </style>
        <h1>RoboTouch · Local results</h1>""",
        f"<p><strong>{mode.get(summary['mode'], 'Local')}</strong> · "
        f"{escape(summary['mode'])} · {escape(summary['model'])} · No formal acceptance</p>",
        *([_REPLAY_LINK] if replay_ready else []),
        f"<dl><div><dt>Matched</dt><dd>{coverage['included_groups']}/{coverage['groups']}</dd></div>"
        f"<div><dt>Clean success</dt><dd>{_label(overall['clean_pct'])}</dd></div>"
        f"<div><dt>Faulty success</dt><dd>{_label(overall['faulty_pct'])}</dd></div>"
        f"<div><dt>Relative drop (mRD)</dt><dd>{_label(overall['mrd_pct'])}</dd></div></dl>",
        f"<p>{finding}</p>",
        f"<p>Matched {coverage['included_groups']} of {coverage['groups']} planned task–seed groups. "
        f"Outside plan: {coverage['unexpected_groups']}. Tasks omitted from averages: {escape(omitted)}.</p>",
        f"<p>Fault wRD {_label(overall['fault_wrd_pct'])} · "
        f"Task wRD {_label(overall['task_wrd_pct'])}</p>",
        "<nav>" + " · ".join(f'<a href="{name}">{name}</a>' for name in _FILES
                             if name.endswith((".json", ".csv"))) + "</nav>",
        "<h2>Relative drop by task and fault</h2>"
        "<p>Orange indicates loss and teal indicates improvement. Color saturates at ±100%. "
        "A dash indicates an undefined value. See summary.json for exclusions.</p>"
        "<section><table><tr><th>Task</th><th>Matched</th><th>Clean</th>",
        *(f'<th title="{escape(name)}">{f}</th>' for f, name in FAULTS.items()),
        "</tr>",
    ]
    for task, metrics in summary["tasks"].items():
        scope = coverage["per_task"][task]
        parts.append(
            f"<tr><th>{escape(task)}</th><td>{scope['included_groups']}/{scope['groups']}</td>"
            f"<td>{_label(metrics['clean_pct'])}</td>"
        )
        parts.extend(_heat(metrics["conditions"][f]["drop_pct"]) for f in FAULTS)
        parts.append("</tr>")
    parts.append("</table></section><h2>Task-equal fault results</h2>"
                 "<section><table><tr><th>Fault</th><th>Success</th><th>Relative drop</th></tr>")
    for f, metrics in summary["faults"].items():
        parts.append(
            f"<tr><th>{f} · {escape(FAULTS[f])}</th><td>{_label(metrics['faulty_pct'])}</td>"
            f"{_heat(metrics['drop_pct'])}</tr>"
        )
    parts.append(
        "</table></section><h2>Episode diagnostics</h2>"
        "<p>All recorded rows, including incomplete groups. See per_seed.csv for individual seeds.</p>"
        "<section><table><tr><th>Task</th><th>Condition</th><th>Status</th>"
        "<th>Outcome</th><th>Reason</th><th>Rows</th></tr>"
    )
    diagnostics = Counter(
        (r["task"], r["condition"], r["status"], r["outcome"], r.get("error") or "—")
        for r in rows
    )
    for labels, n in diagnostics.items():
        cells = "".join(f"<td>{escape(label)}</td>" for label in labels)
        parts.append(f"<tr>{cells}<td>{n}</td></tr>")
    return "\n".join(parts) + "</table></section></html>\n"


def _csv(path: Path, fields, rows):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def export_results(
    directory: Path, rows: list[dict], config: dict, *, allow_progress: bool = False,
    recording: bool = False, replay_ready: bool = False,
) -> dict:
    """Write one report set beside its optional progress log and return the summary."""
    for path in directory.iterdir():
        if allow_progress and path.name == "progress.jsonl":
            continue
        if recording and path.name == "replay" and not path.is_symlink() and path.is_dir():
            continue
        raise FileExistsError(f"expected an empty output directory: {directory}")
    if config["mode"] not in _MODES:
        raise ValueError("unknown local evaluation mode")
    summary = _summary(rows, config)
    for name, data in (("config.json", config), ("summary.json", summary)):
        with (directory / name).open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    extra = sorted({key for row in rows for key in row} - set(_FIELDS))
    _csv(directory / "per_seed.csv", [*_FIELDS, *extra], rows)
    _csv(
        directory / "per_task.csv",
        ["task", "condition", "successes", "n", "rate_pct", "drop_pct"],
        ({"task": task, "condition": c, **cell}
         for task, metrics in summary["tasks"].items()
         for c, cell in metrics["conditions"].items()),
    )
    _csv(
        directory / "per_fault.csv",
        ["fault", "name", "clean_pct", "faulty_pct", "drop_pct"],
        ({"fault": f, "name": FAULTS[f], **metrics}
         for f, metrics in summary["faults"].items()),
    )
    with (directory / "report.html").open("x", encoding="utf-8") as stream:
        stream.write(_html(summary, rows, replay_ready=replay_ready))
    return summary
