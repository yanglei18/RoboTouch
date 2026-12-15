"""Regression guards for local/CI acceptance scripts, with synthetic artifacts only."""

import importlib.util
import io
import tarfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest


def script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "name",
    [
        "../escape.py",
        "/absolute.py",
        "package/runs/results.json",
        "package/src/__pycache__/foo.pyc",
        "package/.env.private",
        "package/node-tokens.json",
        "package/key.pem",
        "package\\escape.py",
    ],
)
def test_release_rejects_unsafe_or_private_members(name):
    with pytest.raises(ValueError, match="archive member"):
        script("check_release").check_member_names([name])


def test_release_rejects_duplicate_members_and_missing_builds(tmp_path):
    checks = script("check_release")
    with pytest.raises(ValueError, match="duplicate"):
        checks.check_member_names(["a.py", "a.py"])
    with pytest.raises(ValueError, match="exactly one"):
        checks.check_archives(tmp_path, tmp_path)


@pytest.mark.parametrize(
    "target, change",
    [
        (None, None),
        ("wheel", "missing"),
        ("wheel", "changed"),
        ("sdist", "missing"),
        ("sdist", "changed"),
        ("license", "missing"),
    ],
)
def test_release_includes_runtime_data_and_license_bytes(tmp_path, target, change):
    root, directory = tmp_path / "repo", tmp_path / "dist"
    directory.mkdir()
    resource = "src/robotactile/integrations/univtac_backend/tasks_v1.json"
    files = {
        resource: b'{"tasks": []}',
        "src/robotactile/__init__.py": b'__version__ = "0"',
    }
    files.update(
        {
            name: b"test fixture"
            for name in (
                "README.md",
                "CONTRIBUTING.md",
                "SECURITY.md",
                "LICENSE",
                "NOTICE",
                "THIRD_PARTY_NOTICES.md",
                "pyproject.toml",
                "uv.lock",
                ".gitignore",
            )
        }
    )
    for name, payload in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    with zipfile.ZipFile(directory / "test.whl", "w") as wheel:
        for name, payload in files.items():
            if not name.startswith("src/"):
                continue
            if name == resource and target == "wheel":
                if change == "missing":
                    continue
                payload = b"changed"
            wheel.writestr(name.removeprefix("src/"), payload)
        for name in ("METADATA", "WHEEL", "RECORD"):
            wheel.writestr("test.dist-info/" + name, b"fixture")
        for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
            if not (target == "license" and name == "LICENSE"):
                wheel.writestr("test.dist-info/licenses/" + name, files[name])
    with tarfile.open(directory / "test.tar.gz", "w:gz") as sdist:
        for name, payload in files.items():
            if name == resource and target == "sdist":
                if change == "missing":
                    continue
                payload = b"changed"
            member = tarfile.TarInfo("test/" + name)
            member.size = len(payload)
            sdist.addfile(member, io.BytesIO(payload))
    checks = script("check_release")
    if target is None:
        result = checks.check_archives(root, directory)
        assert all(
            item["source_files"] == 2 and item["python_files"] == 1 for item in result
        )
    else:
        with pytest.raises(ValueError, match="missing or changed packaged file"):
            checks.check_archives(root, directory)


def test_report_guard_allows_only_exact_optional_torch_cases(tmp_path):
    checks = script("check_test_results")
    root = ET.Element("testsuite")
    ET.SubElement(root, "testcase", classname="tests.core", name="test_ok")
    for name in checks.TORCH_CASES:
        case = ET.SubElement(
            root, "testcase", classname="tests.test_n0_dynamic_input_capture", name=name
        )
        ET.SubElement(
            case, "skipped", message="could not import 'torch': No module named 'torch'"
        )
    path = tmp_path / "report.xml"
    ET.ElementTree(root).write(path)
    assert checks.check_report(path, allow_missing_torch=True) == {
        "passed": 1,
        "skipped": 6,
    }
    with pytest.raises(ValueError, match="unexpected skipped"):
        checks.check_report(path)
    list(root)[1].set("name", "test_unrelated")
    ET.ElementTree(root).write(path)
    with pytest.raises(ValueError, match="unexpected skipped"):
        checks.check_report(path, allow_missing_torch=True)


@pytest.mark.parametrize("kind", ["empty", "failure", "error", "other_skip"])
def test_report_guard_rejects_false_green(tmp_path, kind):
    root = ET.Element("testsuite")
    if kind != "empty":
        case = ET.SubElement(
            root, "testcase", classname="tests.example", name="test_example"
        )
        ET.SubElement(case, "skipped" if kind == "other_skip" else kind)
    path = tmp_path / "report.xml"
    ET.ElementTree(root).write(path)
    with pytest.raises(ValueError):
        script("check_test_results").check_report(path, allow_missing_torch=True)


def test_report_guard_accepts_no_skips(tmp_path):
    path = tmp_path / "report.xml"
    path.write_text(
        '<testsuite><testcase classname="tests.core" name="test_ok"/></testsuite>'
    )
    assert script("check_test_results").check_report(path) == {
        "passed": 1,
        "skipped": 0,
    }
