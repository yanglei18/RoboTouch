"""Reconstruct RobTouch snapshot metrics or use a supplied execution bundle.

The table path is stdlib-only and never contacts a server. The launch path delegates
to the existing batch service; it does not prepare assets or alter a protocol.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Use the same pure-Python metrics as installed clients without requiring a wheel.
sys.path.insert(0, str(ROOT / "src"))
from robotactile import benchmark  # noqa: E402

MATERIALS = ROOT / "examples" / "reproduction"
MODELS = ("n0_twam", "act", "ftp1", "n0_vtla")
# Keep the archival matrix column order. Group by report dimension separately.
CONDITIONS = (
    "Clean",
    *(f for prefix in "FTCA" for f in benchmark.FAULTS if f.startswith(prefix)),
)
FTP_SNAPSHOT = "2026-11-12 cumulative (175 historical + 352 ledger)"


def read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_json(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def snapshot_counts(name: str, rows: list[dict], tasks: dict, source: dict) -> dict:
    """Use integer counts only. The archived percentages are display values."""
    counts = {task: {} for task in tasks}
    for row in rows:
        if row["model"] != name:
            continue
        task, condition = row["task"], row["condition"]
        identity = f"{name}/{task}/{condition}"
        if (row["evidence_type"] != "measured_accepted_snapshot"
                or row["source_id"] != source["source_id"]
                or row["snapshot"] != source["snapshot"]):
            raise ValueError(f"mixed sources for {identity}")
        if task not in tasks or condition not in CONDITIONS or condition in counts[task]:
            raise ValueError(f"unknown or duplicate cell {identity}")
        n, hits = int(row["n"]), int(row["successes"])
        plan = len(tasks[task]["science"]["seeds"])
        if int(row["planned_groups"]) != plan or not (0 <= hits <= n <= plan and n > 0):
            raise ValueError(f"invalid counts for {identity}")
        counts[task][condition] = (hits, n)
    # benchmark.summarize enforces the complete condition set and equal counts.
    return counts


def percent(value: Fraction | None) -> str:
    return "" if value is None else f"{float(value):.4f}"


def drop_fields(result: benchmark.BenchmarkResult) -> dict:
    worst_fault, fault_names = benchmark.worst(result.faults)
    worst_task, task_names = benchmark.worst(result.tasks)
    return {
        "mRD_percent": percent(result.overall.drop),
        "wRD_fault_percent": percent(worst_fault), "worst_faults": "|".join(fault_names),
        "wRD_task_percent": percent(worst_task), "worst_tasks": "|".join(task_names),
        "undefined_tasks": "|".join(t for t, v in result.tasks.items() if v.drop is None),
    }


def derive_model(name: str, counts: dict, planned: int, source: dict) -> tuple:
    result = benchmark.summarize(counts)
    faults = CONDITIONS[1:]
    n = sum(task["Clean"][1] for task in counts.values())
    if n != source["accepted_groups"] or planned != source["planned_groups"]:
        raise ValueError(f"{name} coverage differs from the archived source")
    summary = {
        "model": name, "snapshot": source["snapshot"], "tasks": len(counts),
        "accepted_groups": n, "planned_groups": planned, "unaccepted_groups": planned - n,
        "clean_macro_percent": float(result.overall.clean),
        "noise14_macro_percent": float(result.overall.faulty),
        "clean_micro_percent": 100 * sum(t["Clean"][0] for t in counts.values()) / n,
        "noise14_micro_percent": 100 * sum(t[c][0] for t in counts.values() for c in faults)
        / (n * len(faults)),
        "evidence_type": "measured_accepted_snapshot",
    }
    return result, summary, {"model": name, **drop_fields(result)}


def breakdown(name: str, result: benchmark.BenchmarkResult):
    for axis, comparisons in (("dimension", result.dimensions), ("fault", result.faults),
                              ("task", result.tasks)):
        for key, row in comparisons.items():
            yield {
                "model": name, "axis": axis, "key": key,
                "name": benchmark.FAULTS[key] if axis == "fault" else key,
                "clean_percent": percent(row.clean), "fault_percent": percent(row.faulty),
                "relative_drop_percent": percent(row.drop),
            }


def task_fault_rows(name: str, result: benchmark.BenchmarkResult, counts: dict):
    for task, cells in counts.items():
        for dimension, faults in benchmark.DIMENSIONS.items():
            for fault, label in faults.items():
                comparison = result.cell(task, fault)
                yield {
                    "model": name, "task": task, "dimension": dimension,
                    "condition": fault, "fault": label, "n": cells[fault][1],
                    "clean_successes": cells["Clean"][0], "fault_successes": cells[fault][0],
                    "clean_percent": percent(comparison.clean),
                    "fault_percent": percent(comparison.faulty),
                    "relative_drop_percent": percent(comparison.drop),
                }


def task_scopes(key: str, name: str, counts: dict):
    for scope, tasks in (("archived", tuple(counts)), ("report_task_subset", benchmark.REPORT_TASKS[key]),
                         ("shared_five", benchmark.SHARED_TASKS)):
        result = benchmark.summarize({task: counts[task] for task in tasks})
        yield {
            "model": name, "population": "archived_accepted_counts", "scope": scope,
            "tasks": "|".join(tasks), "task_count": len(tasks),
            "accepted_groups": sum(counts[t]["Clean"][1] for t in tasks),
            "clean_percent": percent(result.overall.clean),
            "fault_percent": percent(result.overall.faulty), **drop_fields(result),
        }


def write_rows(path: Path, rows: list[dict]) -> None:
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def export_tables(model: str, output: Path) -> None:
    lineage = read_json(MATERIALS / "model-lineage.json")
    selected = MODELS if model == "all" else (model,)
    names = {lineage["models"][key]["display_name"] for key in selected}
    output = output.resolve()
    if output.is_relative_to(ROOT):
        raise ValueError("table output must be outside the source checkout")
    source = MATERIALS / "results"
    provenance = read_json(source / "provenance.json")
    count_file = source / "measured-task-condition.csv"
    digest = hashlib.sha256(count_file.read_bytes()).hexdigest()
    if digest != provenance["exported_files"][count_file.name]:
        raise ValueError("count table differs from the archived snapshot")
    records = read_csv(count_file)
    long_rows = [row for row in records if row["model"] in names]
    all_tasks = sorted({t for info in lineage["models"].values() for t in info["tasks"]})
    inputs = [count_file, source / "provenance.json", MATERIALS / "model-lineage.json"]
    summaries, matrix, drops, links = [], [], [], []
    by_axis, by_scope, task_faults = [], [], []
    lines = ["# RobTouch · measured snapshots", "",
             "Derived from integer success counts over accepted groups. Unaccepted groups are excluded.",
             "Task sets, weights and observed denominators differ. No projected or manuscript values enter these tables.",
             "The evidence tier remains engineering. Aggregate counts cannot identify accepted seeds.",
             "An undefined relative drop is shown as NA and left blank in CSV.", ""]
    for key in selected:
        info = lineage["models"][key]
        name = info["display_name"]
        frozen_file = MATERIALS / "frozen" / f"{key}.json"
        inputs.append(frozen_file)
        tasks = read_json(frozen_file)["tasks"]
        if set(tasks) != set(info["tasks"]):
            raise ValueError(f"{name} task sets differ across archived inputs")
        record = provenance["models"][name]
        counts = snapshot_counts(name, long_rows, tasks, record)
        planned = sum(len(t["science"]["seeds"]) for t in tasks.values())
        result, summary, metrics = derive_model(name, counts, planned, record)
        rates = result.rates
        by_axis.extend(breakdown(name, result))
        by_scope.extend(task_scopes(key, name, counts))
        task_faults.extend(task_fault_rows(name, result, counts))
        # The immutable FTP archive has a localized snapshot note.
        if key == "ftp1":
            summary["snapshot"] = FTP_SNAPSHOT
            for row in long_rows:
                if row["model"] == name:
                    row["snapshot"] = FTP_SNAPSHOT
        summaries.append(summary)
        drops.append(metrics)
        lines += [f"## {name}", "",
                  f"Snapshot {summary['snapshot']}. Accepted {summary['accepted_groups']}/{planned} groups.",
                  "", "| Task | n / planned | " + " | ".join(CONDITIONS) + " |",
                  "| --- | ---: | " + " | ".join("---:" for _ in CONDITIONS) + " |"]
        for task in all_tasks:
            entry = {"model": name, "task": task, "accepted_groups": "", "planned_groups": "",
                     "unaccepted_groups": "", "status": "outside_frozen_task_subset",
                     **dict.fromkeys(CONDITIONS, "")}
            matrix.append(entry)
            if task not in tasks:
                continue
            frozen = tasks[task]
            seeds = frozen["science"]["seeds"]
            n = counts[task]["Clean"][1]
            entry.update(accepted_groups=n, planned_groups=len(seeds), unaccepted_groups=len(seeds) - n,
                         status="complete_snapshot" if n == len(seeds) else "partial_snapshot")
            entry.update({c: float(rates[task][c]) for c in CONDITIONS})
            binding = info["tasks"][task]
            if binding["protocol"]["file_sha256"] != frozen["protocol_file_sha256"]:
                raise ValueError(f"{name}/{task} protocol identity differs")
            checkpoint = binding["checkpoint"]
            links.append({
                "model": name, "task": task, "campaign": info["campaign_id"],
                "source_id": record["source_id"], "snapshot": summary["snapshot"],
                "accepted_groups": n, "planned_groups": len(seeds),
                "planned_seeds": json.dumps(seeds), "accepted_seed_ids": "unavailable",
                "checkpoint_sha256": checkpoint["checkpoint_sha256"],
                "model_code_commit": checkpoint.get("model_code_commit"),
                "protocol_file_sha256": frozen["protocol_file_sha256"],
                "evidence_tier": frozen["science"]["evidence_tier"],
            })
            values = [f"{entry[c]:.2f}%" for c in CONDITIONS]
            lines.append(f"| {task} | {n}/{len(seeds)} | " + " | ".join(values) + " |")
        lines += ["", f"Task-equal Clean {summary['clean_macro_percent']:.4f}%, "
                  f"mean over 14 faults {summary['noise14_macro_percent']:.4f}%.",
                  f"Relative drops (%) — mean {metrics['mRD_percent'] or 'NA'}, "
                  f"worst fault {metrics['wRD_fault_percent'] or 'NA'}, "
                  f"worst task {metrics['wRD_task_percent'] or 'NA'}.", ""]
        if metrics["undefined_tasks"]:
            lines += [f"Zero Clean prevents a full-set worst-task drop for {metrics['undefined_tasks']}.", ""]
    output.mkdir(parents=True, exist_ok=False)
    write_rows(output / count_file.name, long_rows)
    write_rows(output / "measured-task-matrix-percent.csv", matrix)
    write_rows(output / "measured-model-summary.csv", summaries)
    write_rows(output / "snapshot-relative-drops.csv", drops)
    write_rows(output / "snapshot-by-axis.csv", by_axis)
    write_rows(output / "snapshot-task-fault.csv", task_faults)
    write_rows(output / "snapshot-task-scopes.csv", by_scope)
    write_rows(output / "task-lineage.csv", links)
    write_json(output / "source-provenance.json", provenance)
    (output / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    write_json(output / "export.json", {
        "kind": "accepted_snapshot_from_integer_counts_v1",
        "models": list(selected),
        "unit": "task_seed_group_clean_plus_14_faults",
        "population": "accepted_only",
        "evidence_tier": provenance["evidence_tier"],
        "canonical_contract_sha256": provenance["canonical_contract_sha256"],
        "per_seed_outcomes_available": False,
        "manuscript_match": "unresolved",
        "report_task_subset": "archived counts restricted to report task names only",
        "report_f6_recovery_match": False,
        "source_files_sha256": {str(p.relative_to(MATERIALS)): hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in inputs},
        "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "metrics_sha256": hashlib.sha256(Path(benchmark.__file__).read_bytes()).hexdigest(),
        "files_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in sorted(output.iterdir()) if p.is_file()},
    })
    print(f"Reconstructed accepted snapshot tables in {output}")


def science_projection(protocol: dict) -> dict:
    result = {key: protocol[key] for key in
              ("models", "tasks", "seeds", "conditions", "acceptance", "evidence_tier")}
    result["semantics"] = {key: value for key, value in protocol["semantics"].items()
                           if key != "component_cases"}
    return result


def launch(args: argparse.Namespace) -> int:
    """Check recorded science/cohort, then use the ordinary batch-service entry."""
    batch = args.batch.resolve(strict=True)
    queue_path, fleet_path = batch / "queue.json", batch / "fleet.json"
    queue, fleet = read_json(queue_path), read_json(fleet_path)
    reference = read_json(MATERIALS / "frozen" / f"{args.model}.json")
    seen = set()
    expected_groups = set()
    for context in queue["contexts"]:
        protocol = context["protocol"]
        if len(protocol["tasks"]) != 1:
            raise ValueError("expected one recorded task per context")
        task = protocol["tasks"][0]
        if task in seen or task not in reference["tasks"]:
            raise ValueError("duplicate or unsupported task context")
        expected = reference["tasks"][task]["science"]
        if science_projection(protocol) != expected:
            raise ValueError(f"frozen science differs for {task}; no automatic rewriting")
        seen.add(task)
        expected_groups.update((expected["models"][0], task, seed) for seed in expected["seeds"])
    groups = [(row["key"]["model"], row["key"]["task"], row["key"]["seed"])
              for row in queue["groups"]]
    if seen != set(reference["tasks"]) or set(groups) != expected_groups or len(groups) != len(expected_groups):
        raise ValueError("a fresh complete cohort is required; continuation/retry queues are not paper reruns")
    if fleet.get("queue") != queue:
        raise ValueError("fleet and queue differ")
    tokens = args.tokens.resolve(strict=True)
    if not tokens.is_file():
        raise ValueError("explicit external node-token file required")
    state = args.state.resolve()
    if state.exists():
        raise ValueError("state already exists; use the established service to resume, never this fresh-run entry")
    if not 1 <= args.port <= 65535 or args.max_restarts < 0:
        raise ValueError("invalid coordinator port or control restart limit")
    command = [sys.executable, "-m", "robotactile.cli", "batch-serve",
               "--plan", str(queue_path), "--fleet", str(fleet_path),
               "--state", str(state), "--tokens", str(tokens),
               "--port", str(args.port), "--fleet-status", str(state / "fleet-status.json"),
               "--max-restarts", str(args.max_restarts)]
    if not args.execute:
        print(json.dumps({"launches": 0, "command": command,
                          "scope": "science/cohort comparison only; assets, runtime and version binding are not verified"}, indent=2))
        return 0
    # Existing control code owns singleton locking, model binding and acceptance.
    # This wrapper does not deploy, regenerate protocols, import results or grant retries.
    return subprocess.run(command, check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    describe = commands.add_parser("describe", help="read the recorded model/version/assets mapping")
    describe.add_argument("--model", choices=(*MODELS, "all"), default="all")
    tables = commands.add_parser("tables", help="reconstruct snapshots from accepted counts without a GPU")
    tables.add_argument("--model", choices=(*MODELS, "all"), default="all")
    tables.add_argument("--output", type=Path, required=True)
    run = commands.add_parser("launch", help="use a complete external execution bundle; preview by default")
    run.add_argument("--model", choices=MODELS, required=True)
    run.add_argument("--batch", type=Path, required=True)
    run.add_argument("--tokens", type=Path, required=True)
    run.add_argument("--state", type=Path, required=True)
    run.add_argument("--port", type=int, required=True)
    run.add_argument("--max-restarts", type=int, required=True)
    run.add_argument("--execute", action="store_true", help="actually launch GPU evaluation through batch-serve")
    args = parser.parse_args()
    try:
        if args.action == "tables":
            export_tables(args.model, args.output)
        elif args.action == "describe":
            document = read_json(MATERIALS / "model-lineage.json")
            document["models"]["ftp1"]["result_reference"]["snapshot"] = FTP_SNAPSHOT
            print(json.dumps(document if args.model == "all" else document["models"][args.model],
                             ensure_ascii=False, indent=2))
        else:
            return launch(args)
    except (OSError, ValueError, KeyError, StopIteration) as error:
        parser.exit(2, f"reproduction input error: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
