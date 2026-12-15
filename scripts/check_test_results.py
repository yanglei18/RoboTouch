"""Fail CI on empty/failed suites or unexpected skips; stdlib only."""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from pathlib import Path

TORCH_CASES = {
    "test_actual_encoder_prefix_controls_hash_and_bytes",
    "test_unavailable_never_substitutes_observation_copy[byte_limit]",
    "test_unavailable_never_substitutes_observation_copy[reconstruction]",
    "test_unavailable_never_substitutes_observation_copy[missing_event]",
    "test_unavailable_never_substitutes_observation_copy[unbound]",
    "test_nonquery_reset_commit_are_each_called_once_without_capture",
}


def check_report(path: Path, *, allow_missing_torch: bool = False) -> dict[str, int]:
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))
    if not cases or list(root.iter("failure")) or list(root.iter("error")):
        raise ValueError("empty or failed test report")
    skipped = [case for case in cases if case.find("skipped") is not None]
    if skipped:
        expected = {
            ("tests.test_n0_dynamic_input_capture", name) for name in TORCH_CASES
        }
        actual = {(case.get("classname"), case.get("name")) for case in skipped}
        if (
            not allow_missing_torch
            or len(skipped) != len(TORCH_CASES)
            or actual != expected
            or any(
                "No module named 'torch'" not in case.find("skipped").get("message", "")
                for case in skipped
            )
        ):
            raise ValueError("unexpected skipped tests; inspect optional dependencies")
    return {"passed": len(cases) - len(skipped), "skipped": len(skipped)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--allow-missing-torch", action="store_true")
    args = parser.parse_args()
    print(check_report(args.report, allow_missing_torch=args.allow_missing_torch))
