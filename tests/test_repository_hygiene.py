"""Keep this standalone checkout documented, packageable and source-only."""

import ast
import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
CURRENT = "mechanism_driven_v3_f3_pronounced_f4_dynamic50_80_a2_60_index1.json"


def test_markdown_local_links_resolve_in_checkout():
    documents = [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]
    documents.extend((ROOT / "examples").rglob("*.md"))
    missing = []
    for document in documents:
        text = re.sub(r"```.*?```", "", document.read_text(), flags=re.S)
        for target in re.findall(r"\]\(([^\s)]+)(?:\s+[^)]*)?\)", text):
            url = urlsplit(target.strip("<>"))
            if url.scheme or url.netloc or not url.path:
                continue
            path = (document.parent / unquote(url.path)).resolve()
            if not path.is_relative_to(ROOT) or not path.exists():
                missing.append((str(document.relative_to(ROOT)), target))
    assert not missing, missing


def test_current_protocol_is_explicit_and_historical_templates_are_catalogued():
    catalog = (ROOT / "examples/protocols/README.md").read_text()
    readme = (ROOT / "README.md").read_text()
    assert CURRENT in readme and CURRENT in catalog
    protocols = sorted((ROOT / "examples/protocols").glob("*.json"))
    assert protocols
    for path in protocols:
        assert path.name in catalog, path.name
        assert isinstance(json.loads(path.read_text()), dict)
    contract = json.loads((ROOT / "examples/protocols" / CURRENT).read_text())
    assert type(contract["fault_timing"]["start_index"]) is int
    assert contract["fault_timing"]["start_index"] == 1
    assert contract["fault_timing"]["f1_rise_duration_frames"] == 6
    rows = {row["label"]: row for row in contract["live_conditions"]}
    assert rows["F4-s5"]["f4_area_profile"] == "intermittent_boundary_50_80_v1"
    assert rows["A2-s5"]["dose"] == 0.6
    assert rows["F3-s5"]["f3_intensity_variant"] == "pronounced_boundary_v1"


def test_package_metadata_and_sdist_paths_match_checkout():
    # stdlib-only on Python 3.10 as well; these fields are simple literal strings.
    text = (ROOT / "pyproject.toml").read_text()
    declared = re.search(r'^version = "([^"]+)"$', text, flags=re.M).group(1)
    package = ast.parse((ROOT / "src/robotactile/__init__.py").read_text())
    versions = [
        ast.literal_eval(node.value)
        for node in package.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "__version__"
            for target in node.targets
        )
    ]
    assert versions == [declared]
    section = text.split("[tool.hatch.build.targets.sdist]", 1)[1].split("\n[", 1)[0]
    includes = ast.literal_eval(
        re.search(r"^include = (.+)$", section, flags=re.M).group(1)
    )
    assert all((ROOT / path).exists() for path in includes)
    assert not {"runs", ".venv", "artifacts", ".git"}.intersection(includes)


def test_source_tree_does_not_embed_generated_experiment_artifacts():
    disallowed = {".mp4", ".npz", ".sqlite", ".ckpt", ".safetensors", ".whl", ".log"}
    unexpected = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "src").rglob("*")
        if path.is_file() and path.suffix in disallowed
    ]
    assert not unexpected, unexpected
