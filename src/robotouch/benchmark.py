"""RoboTouch taxonomy and task-equal metrics for a single evaluation cohort.

This module uses the standard library only. It consumes success counts and
never starts a policy, resolves weights, or grants an episode acceptance.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from statistics import mean

# Display names follow the technical report. The kernel keeps its stable IDs.
DIMENSIONS = {
    "Observation Availability": {
        "A1-s5": "Stream Absence",
        "A2-s5": "Frame Erasure",
    },
    "Signal Fidelity": {
        "F1-s5": "Global Response Drift",
        "F2-s5": "Spatial Sensitivity Attenuation",
        "F3-s5": "Persistent Surface Artifact",
        "F4-s5": "Local Nonresponsive Patch",
        "F5-s5": "Contact Shape Distortion",
        "F6-s5": "Residual Imprint",
        "F7-s5": "High-Load Saturation",
    },
    "Temporal Integrity": {
        "T1-s5": "Fixed Latency",
        "T2-s5": "Sample and Hold",
        "T3-s5": "Cross-Sensor Skew",
    },
    "Contextual Consistency": {
        "C1-s5": "Sensor Identity Swap",
        "C2-s5": "Frame Misregistration",
    },
}
FAULTS = {code: name for group in DIMENSIONS.values() for code, name in group.items()}

# Report task sets are for analysis only. These constants cannot change a queue.
ALL_TASKS = (
    "insert_HDMI", "insert_hole", "insert_tube", "grasp_classify",
    "lift_can", "lift_bottle", "pull_out_key", "put_bottle_in_shelf",
)
REPORT_TASKS = {
    "act": ALL_TASKS,
    "ftp1": tuple(t for t in ALL_TASKS if t not in {"insert_HDMI", "grasp_classify"}),
    "n0_twam": ALL_TASKS,
    "n0_vtla": tuple(t for t in ALL_TASKS if t != "lift_bottle"),
}
SHARED_TASKS = tuple(
    task for task in ALL_TASKS if all(task in tasks for tasks in REPORT_TASKS.values())
)


@dataclass(frozen=True)
class Comparison:
    """Task-equal rates in percent. A zero Clean rate leaves the drop undefined."""

    clean: Fraction
    faulty: Fraction

    @property
    def drop(self) -> Fraction | None:
        return 100 * (self.clean - self.faulty) / self.clean if self.clean else None


def worst(rows: Mapping[str, Comparison]) -> tuple[Fraction | None, tuple[str, ...]]:
    """Return every maximizer. Never silently discard an undefined task."""
    drops = {key: row.drop for key, row in rows.items()}
    if not drops or None in drops.values():
        return None, ()
    peak = max(value for value in drops.values() if value is not None)
    return peak, tuple(key for key, value in drops.items() if value == peak)


@dataclass(frozen=True)
class BenchmarkResult:
    """The overall drop is mRD. Use worst() on faults or tasks for wRD."""

    rates: dict[str, dict[str, Fraction]]
    overall: Comparison
    faults: dict[str, Comparison]
    dimensions: dict[str, Comparison]
    tasks: dict[str, Comparison]

    def cell(self, task: str, fault: str) -> Comparison:
        """Compare one fault to Clean within a single task."""
        if fault not in FAULTS:
            raise KeyError(f"unknown S5 fault: {fault}")
        row = self.rates[task]
        return Comparison(row["Clean"], row[fault])


def summarize(counts: Mapping[str, Mapping[str, tuple[int, int]]]) -> BenchmarkResult:
    """Compute the report metrics from task -> condition -> (successes, n).

    Supply one model and one cohort per call. Clean and all fourteen faults
    must cover the same episodes within a task. Equal counts are necessary
    but cannot establish that the individual seed IDs match.
    """
    if not counts:
        raise ValueError("at least one task is required")
    rates = {}
    for task, cells in counts.items():
        if set(cells) != {"Clean", *FAULTS}:
            raise ValueError(f"{task} requires Clean and the fourteen S5 faults")
        rates[task] = {}
        for condition, (hits, n) in cells.items():
            if (
                type(n) is not int or type(hits) is not int
                or n <= 0 or not 0 <= hits <= n or n != cells["Clean"][1]
            ):
                raise ValueError(f"invalid or unmatched counts for {task}/{condition}")
            rates[task][condition] = Fraction(100 * hits, n)

    clean = mean(row["Clean"] for row in rates.values())
    faults = {f: Comparison(clean, mean(row[f] for row in rates.values())) for f in FAULTS}
    dimensions = {
        name: Comparison(clean, mean(faults[f].faulty for f in group))
        for name, group in DIMENSIONS.items()
    }
    tasks = {
        task: Comparison(row["Clean"], mean(row[f] for f in FAULTS))
        for task, row in rates.items()
    }
    # Weight the 14 faults equally. The four dimensions contain different counts.
    overall = Comparison(clean, mean(row.faulty for row in faults.values()))
    return BenchmarkResult(rates, overall, faults, dimensions, tasks)
