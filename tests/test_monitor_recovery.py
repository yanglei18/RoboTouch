"""Read-only monitor preserves recovery facts and escapes bounded diagnostics."""

from robotactile.monitor import _PAGE, monitor_view


def test_monitor_retains_recovery_and_node_diagnostics():
    node = {
        "observed_at_unix": 100,
        "batch": {
            "terminal": True,
            "successful": False,
            "recovery_blockers": {"attempt-1": "authorization_required"},
        },
        "control_transport": {
            "rpc": {
                "inflight": [],
                "last_call": {"method": "node_view", "outcome": "failed"},
            }
        },
        "node": {"local_supervision": {"healthy": False}},
        "publication": {"pending_commit_attempt_ids": ["attempt-1"]},
    }
    snapshot = {
        "observed_at_unix": 100,
        "batch": node["batch"],
        "nodes": {"node-1": {"snapshot": node, "availability": "current"}},
    }
    view = monitor_view(snapshot, now=101)
    assert view["snapshot"]["batch"] == node["batch"]
    assert view["snapshot"]["nodes"]["node-1"]["snapshot"] == node
    assert not view["snapshot"]["batch"]["successful"]


def test_monitor_template_uses_bounded_escaped_diagnostic_fields():
    for field in (
        "recovery_blockers",
        "sn.control_transport",
        "sn.node?.local_supervision",
        "sn.publication",
    ):
        assert field in _PAGE
    assert "batch.successful===true" in _PAGE
    assert "No schedulable work" in _PAGE and "not successful completion" in _PAGE
    assert "Queue stopped" not in _PAGE
    assert "rows.slice(0,200)" in _PAGE
    assert "esc(JSON.stringify(value??null,null,2).slice(0,12000))" in _PAGE
    assert "${esc(attempt)}" in _PAGE and "${esc(reason)}" in _PAGE
