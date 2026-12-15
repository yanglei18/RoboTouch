"""Real CPU subprocess/fork/reap checks; Linux additionally uses native prctl.

On macOS only /proc identity and prctl are adapted in the isolated test parent.
Fork, exec, exits and waitpid/ECHILD remain real. This is not Linux qualification.
"""

import json
import subprocess
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from robotactile.execution_identity import resolve_identity
from robotactile.protocol import content_hash
from robotactile.results import ExecutionOwner
from robotactile.runtime import PythonRuntime

UUID = "GPU-12345678-1234-1234-1234-123456789abc"
SOURCE = str(Path(__file__).resolve().parents[1] / "src")
WRAPPER = r'''
import json,os,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from robotactile import _container_guardian as guardian
if sys.platform!='linux':
 guardian.set_subreaper=lambda:None
 guardian.process_identity=lambda pid:(os.getppid(),str(pid),'R')
mode=sys.argv[3]
if mode=='subreaper_error':
 def fail():raise OSError('fixture subreaper init error')
 guardian.set_subreaper=fail
if mode=='fork_error':
 def fail():raise OSError('fixture fork error')
 guardian.os.fork=fail
if mode=='postfork_error':
 original=guardian.write_json
 def write(path,status):
  if status.get('stage')=='running':
   time.sleep(.2)
   raise RuntimeError('fixture parent failure after real child exited')
  return original(path,status)
 guardian.write_json=write
sys.exit(guardian.run(Path(sys.argv[2])))
'''


@pytest.fixture
def attempt(tmp_path):
    state = tmp_path / "executor"
    state.mkdir(mode=0o700)
    root = state / "attempt"
    root.mkdir(mode=0o700)
    identity = resolve_identity(None)
    owner = ExecutionOwner("a" * 64, "11673", "boot", UUID, 1, "fixture-worker", "b" * 64)
    manifest = {"owner": asdict(owner), "owner_sha256": owner.sha256, "invocation_id": "fixture-invocation",
                "execution_identity": identity.to_dict(), "runtime_deadline": time.monotonic() + 10,
                "close_grace_s": .2, "stop_s": 1,
                "recipe": {"argv": [sys.executable, "-c", "print('real CPU child');raise SystemExit(0)"],
                           "working_directory": str(root), "user": None}}
    return root, manifest


def execute(root, manifest, mode="normal"):
    (root / "manifest.json").write_text(json.dumps(manifest))
    completed = subprocess.run([sys.executable, "-c", WRAPPER, SOURCE, str(root), mode],
                               capture_output=True, text=True, timeout=10, start_new_session=True)
    assert completed.returncode == 0, completed.stderr
    status = json.loads((root / "status.json").read_text())
    assert status["owner_sha256"] == manifest["owner_sha256"]
    assert status["invocation_id"] == manifest["invocation_id"]
    assert status["terminal"] is True and status["children_reaped"] is True
    assert status["stage"] == "reaped"
    return status


@pytest.mark.parametrize("damage,stage", [("subreaper_error", "subreaper"), ("fork_error", "fork"),
                                         ("identity", "execution_identity"), ("opt_in", "graphics_environment"),
                                         ("log", "worker_log_open"), ("stderr", "worker_stderr_open")])
def test_actual_prefork_failures_leave_bound_failure_terminal(attempt, damage, stage):
    root, manifest = attempt
    if damage == "identity":
        manifest["execution_identity"] = replace(resolve_identity(None), home="/fixture-other-home").to_dict()
    elif damage == "opt_in":
        (root.parent / "graphics-profile.json").write_text("{")
        (root.parent / "graphics-profile.json").chmod(0o600)
    elif damage in ("log", "stderr"):
        (root / ("worker.log" if damage == "log" else "worker.stderr.log")).write_text("preserve existing file")
    status = execute(root, manifest, damage)
    assert status["worker_spawned"] is False and status["launch_phase"] == "preparing"
    assert "worker_pid" not in status
    assert status["exit_code"] == 70
    assert status["failure"]["phase"] == "preparing" and status["failure"]["stage"] == stage
    assert status["failure"]["type"] and status["failure"]["message"]


@pytest.mark.parametrize("code", [0, 23])
def test_actual_worker_exit_is_reaped_and_not_prefork_failure(attempt, code):
    root, manifest = attempt
    manifest["recipe"]["argv"][-1] = f"print('real CPU child');raise SystemExit({code})"
    status = execute(root, manifest)
    assert status["worker_spawned"] is True and status["launch_phase"] == "child_spawned"
    assert status["exit_code"] == code and status["worker_exit_code"] == code
    assert "failure" not in status
    assert "real CPU child" in (root / "worker.log").read_text()


def test_actual_exec_failure_closes_child_lifecycle(attempt):
    root, manifest = attempt
    manifest["recipe"]["argv"] = ["/fixture/missing-executable"]
    status = execute(root, manifest)
    assert status["worker_spawned"] is True and status["exit_code"] == 127
    assert "worker launch failed: FileNotFoundError" in (root / "worker.stderr.log").read_text()


def test_actual_child_spawn_prevents_parent_error_becoming_prefork_failure(attempt):
    root, manifest = attempt
    status = execute(root, manifest, "postfork_error")
    assert status["worker_spawned"] is True and status["worker_pid"] > 0
    assert status["launch_phase"] == "child_spawned" and status["failure"]["phase"] == "child_spawned"
    assert status["exit_code"] == 70 and status["worker_exit_code"] == 0


def test_health_probe_role_bypasses_worker_opt_in_in_real_subprocess(attempt):
    root, manifest = attempt
    executable = root / "cpu-probe-python"
    executable.write_text(f"#!{sys.executable}\nprint('CPU probe-role fixture; no GPU test')\n")
    executable.chmod(0o700)
    nonce = "a" * 32
    owner = ExecutionOwner(content_hash(nonce), "container-probe", "boot", UUID, 1, "probe-" + nonce, "b" * 64)
    recipe = PythonRuntime(python=str(executable), pythonpath=(SOURCE,)).recipe(
        "robotactile.linux_executor", ("probe", UUID, "--functional"), workspace=None)
    manifest.update(owner=asdict(owner), owner_sha256=owner.sha256,
                    recipe={**asdict(recipe), "argv": list(recipe.argv)})
    (root.parent / "graphics-profile.json").write_text("malformed worker-only opt-in must not affect probe")
    (root.parent / "graphics-profile.json").chmod(0o600)
    status = execute(root, manifest)
    assert status["worker_spawned"] is True and status["exit_code"] == 0
    assert not (root / "graphics-home").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="native Linux subreaper requires /proc/prctl")
def test_native_linux_guardian_reaps_real_worker_and_grandchild(attempt):
    root, manifest = attempt
    marker = root / "grandchild-done"
    ready = root / "grandchild-ready"
    child = ("import signal,time;from pathlib import Path;"
             "signal.signal(signal.SIGTERM,lambda *_:None);"
             f"Path({str(ready)!r}).write_text('ready');time.sleep(.15);"
             f"Path({str(marker)!r}).write_text('done')")
    parent = f"""import subprocess,sys,time
from pathlib import Path
subprocess.Popen([sys.executable,'-c',{child!r}],start_new_session=True)
deadline=time.monotonic()+3
while not Path({str(ready)!r}).exists() and time.monotonic()<deadline:time.sleep(.01)
if not Path({str(ready)!r}).exists():raise RuntimeError('grandchild did not initialize')
# Exit without waiting: only a real subreaper can reap the adopted setsid child.
"""
    manifest["recipe"]["argv"] = [sys.executable, "-c", parent]
    manifest["close_grace_s"] = 1.0
    status = execute(root, manifest)
    assert marker.read_text() == "done" and status["exit_code"] == 0
