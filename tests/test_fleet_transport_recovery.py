"""Owned SSH transport recovery, with no SSH or remote processes started."""

import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from robotactile import fleet


@pytest.fixture
def transport(monkeypatch):
    processes = []

    class Process:
        def __init__(self, argv, **kwargs):
            self.argv = argv
            self.returncode = None
            self.signals = []
            self.waits = []
            self.stubborn = False
            socket_index = max(i for i, value in enumerate(argv) if value == "-S")
            self.socket = Path(argv[socket_index + 1])
            self.socket.touch()
            processes.append(self)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.signals.append("terminate")
            if not self.stubborn:
                self.returncode = -15

        def kill(self):
            self.signals.append("kill")
            self.returncode = -9

        def wait(self, timeout):
            self.waits.append(timeout)
            if self.returncode is None:
                raise subprocess.TimeoutExpired("owned master", timeout)
            return self.returncode

    monkeypatch.setattr(fleet.subprocess, "Popen", Process)
    def close(process):
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    monkeypatch.setattr(fleet, "_close_transport_group", close)
    monkeypatch.setattr(fleet, "_install_forward", lambda *args: None)
    monkeypatch.setattr(fleet, "_probe_coordinator", lambda *args: None)
    node = {
        "ssh": {"host": "example.invalid", "port": 22},
        "coordinator_local_port": 12345,
        "plan": {"coordinator_url": "http://127.0.0.1:23456"},
    }
    return node, processes


@pytest.mark.parametrize("failure", [
    TimeoutError("read timeout"), ConnectionError("connection lost"),
    subprocess.TimeoutExpired("observation", 1),
])
def test_transport_failure_reaps_owned_master_and_reconnects(monkeypatch, transport, failure):
    node, processes = transport
    calls = []

    def dispatch(node, timeout, *, control_path):
        calls.append(control_path)
        if len(calls) == 1:
            raise failure
        return {"state": "starting"}

    monkeypatch.setattr(fleet, "dispatch_node", dispatch)
    with fleet._ssh_session(node) as (send, status):
        with pytest.raises(type(failure)):
            send(node, 1)
        assert processes[0].signals == ["terminate"]
        assert processes[0].waits == [5]
        assert not processes[0].socket.exists()
        assert send(node, 1) == {"state": "starting"}
        assert status["connections"] == 2
        assert processes[1].signals == []
        for process in processes:
            assert "-R" not in process.argv
    assert processes[1].signals == ["terminate"]


@pytest.mark.parametrize("reply", [
    {"state": "starting"},
    {"state": "unknown", "owner_alive": {"pid": 123}},
    ValueError("plan hash mismatch"), PermissionError("authentication rejected"),
])
def test_readiness_or_validation_does_not_reset_master(monkeypatch, transport, reply):
    node, processes = transport

    def dispatch(*args, **kwargs):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(fleet, "dispatch_node", dispatch)
    with fleet._ssh_session(node) as (send, status):
        for _ in range(2):
            if isinstance(reply, Exception):
                with pytest.raises(type(reply)):
                    send(node, 1)
            else:
                assert send(node, 1) == reply
        assert status["connections"] == 1
        assert processes[0].signals == []


def test_readiness_timeout_reaps_and_reconnects(monkeypatch, transport):
    node, processes = transport
    original = fleet.subprocess.Popen

    def start(*args, **kwargs):
        process = original(*args, **kwargs)
        if len(processes) == 1:
            process.socket.unlink()
        return process

    monkeypatch.setattr(fleet.subprocess, "Popen", start)
    monkeypatch.setattr(fleet, "dispatch_node", lambda *a, **kw: {"state": "starting"})
    with fleet._ssh_session(node) as (send, status):
        with pytest.raises(subprocess.TimeoutExpired, match="readiness"):
            send(node, 0)
        assert processes[0].signals == ["terminate"]
        assert send(node, 1) == {"state": "starting"}
        assert status["connections"] == 2


def test_stubborn_owned_master_gets_bounded_kill(monkeypatch, transport):
    node, processes = transport

    def dispatch(*args, **kwargs):
        processes[0].stubborn = True
        raise TimeoutError("read timeout")

    monkeypatch.setattr(fleet, "dispatch_node", dispatch)
    with fleet._ssh_session(node) as (send, status):
        with pytest.raises(TimeoutError):
            send(node, 1)
        assert processes[0].signals == ["terminate", "kill"]
        assert processes[0].waits == [5, 5]
        assert status["close"] == "master_reaped"


def test_master_options_override_user_multiplexing(monkeypatch, transport):
    node, processes = transport
    monkeypatch.setattr(fleet, "dispatch_node", lambda *a, **kw: {})
    with fleet._ssh_session(node) as (send, _):
        send(node, 1)
        argv = processes[0].argv
        assert "IPQoS=none" in argv
        assert "Compression=yes" in argv
        assert "ControlMaster=no" in argv
        assert "ControlPersist=no" in argv
        assert "ForkAfterAuthentication=no" in argv
        assert argv[argv.index("-S") + 1] == "none"
        assert argv.index("-M") > argv.index("ControlMaster=no")
        assert argv[-1] == "example.invalid"
        assert argv[argv.index("-M") + 1] == "-N"


@pytest.mark.parametrize("jump,host,user,port", [
    ("gateway", "gateway", None, None),
    ("operator@gateway:2222", "gateway", "operator", "2222"),
    ("operator@[::1]:2222", "::1", "operator", "2222"),
])
def test_jump_child_is_isolated_and_preserves_route(jump, host, user, port):
    identity = "/private/key's name%token"
    node = {"ssh": {"host": "target", "port": 22, "proxy_jump": jump,
                    "identity_file": identity}}
    argv = fleet._ssh_options(node)
    command = next(value.removeprefix("ProxyCommand=") for value in argv
                   if value.startswith("ProxyCommand="))
    child = shlex.split(command)
    assert "Compression=yes" in argv
    assert "-J" not in argv
    assert child[-1] == host
    if port:
        assert child[child.index("-p") + 1] == port
    else:
        assert "-p" not in child
    assert child[child.index("-i") + 1] == identity.replace("%", "%%")
    assert child[child.index("-S") + 1] == "none"
    assert child[child.index("-W") + 1] == "[%h]:%p"
    assert {"IPQoS=none", "Compression=yes", "ControlMaster=no", "ControlPersist=no",
            "ProxyCommand=none", "ProxyJump=none"} <= set(child)
    if user:
        assert child[child.index("-l") + 1] == user
    else:
        assert "-l" not in child


@pytest.mark.parametrize("jump", ["a; touch /tmp/no", "a,b", "-bad", "host:0", "host:65536"])
def test_invalid_jump_is_rejected(jump):
    with pytest.raises(ValueError, match="proxy_jump"):
        fleet._ssh_options({"ssh": {"host": "target", "port": 22, "proxy_jump": jump}})


def test_observation_channel_cannot_fall_back_to_jump():
    node = {"ssh": {"host": "target", "port": 22, "proxy_jump": "user@jump:2222"},
            "pythonpath": ["/source"], "python": "/bin/python", "plan": {},
            "plan_path": "/plan.json"}
    argv = fleet._ssh_command(node, control_path=Path("/private/owned"))
    assert "Compression=yes" in argv
    assert [x for x in argv if x.startswith("ProxyCommand=")] == ["ProxyCommand=false"]
    assert "-J" not in argv and "-R" not in argv
    assert "/private/owned" in argv


def test_forward_ack_and_health_precede_dispatch(monkeypatch, transport):
    node, processes = transport
    calls = []
    monkeypatch.setattr(fleet, "_install_forward", lambda *a: calls.append("ack"))
    monkeypatch.setattr(fleet, "_probe_coordinator", lambda *a: calls.append("health"))
    monkeypatch.setattr(fleet, "dispatch_node", lambda *a, **kw: calls.append("dispatch") or {})
    with fleet._ssh_session(node) as (send, _):
        send(node, 1)
        send(node, 1)
    assert calls == ["ack", "health", "dispatch", "dispatch"]


@pytest.mark.parametrize("stage", ["_install_forward", "_probe_coordinator"])
def test_failed_readiness_never_dispatches(monkeypatch, transport, stage):
    node, processes = transport
    def fail(*args):
        raise ConnectionError("reverse path unavailable")
    monkeypatch.setattr(fleet, stage, fail)
    monkeypatch.setattr(fleet, "dispatch_node", lambda *a, **kw: pytest.fail("not ready"))
    with fleet._ssh_session(node) as (send, status):
        with pytest.raises(ConnectionError):
            send(node, 1)
        assert processes[0].signals == ["terminate"]
        assert status["close"] == "master_reaped"


def test_forward_install_uses_synchronous_mux(monkeypatch):
    node = {"ssh": {"host": "host", "port": 22}, "coordinator_local_port": 123,
            "plan": {"coordinator_url": "http://127.0.0.1:456"}}
    calls = []
    monkeypatch.setattr(fleet, "_bounded_transport", lambda *args: calls.append(args))
    fleet._install_forward(node, Path("/owned/control"), 3)
    argv, timeout = calls[0]
    assert argv[argv.index("-O") + 1] == "forward"
    assert argv[argv.index("-R") + 1] == "127.0.0.1:456:127.0.0.1:123"
    assert "ProxyCommand=false" in argv
    assert timeout == 3


@pytest.mark.parametrize("code,payload,valid", [
    (200, {"schema": "robotactile.coordinator-health.v1", "queue_sha256": "q"}, True),
    (501, {}, False),
    (200, {"schema": "wrong", "queue_sha256": "q"}, False),
    (200, {"schema": "robotactile.coordinator-health.v1", "queue_sha256": "old"}, False),
    (200, {"padding": "x" * 9000}, False),
])
def test_readonly_probe_validates_identity_without_proxy(monkeypatch, code, payload, valid):
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    original = subprocess.run
    def run(argv, **kwargs):
        return original(shlex.split(argv[-1]), **kwargs)
    monkeypatch.setattr(fleet.subprocess, "run", run)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    node = {"ssh": {"host": "unused", "port": 22}, "python": sys.executable,
            "coordinator_local_port": 123,
            "plan": {"coordinator_url": f"http://127.0.0.1:{server.server_port}",
                     "queue_sha256": "q"}}
    try:
        if valid:
            fleet._probe_coordinator(node, Path("/owned/control"), 3)
        else:
            with pytest.raises(ConnectionError):
                fleet._probe_coordinator(node, Path("/owned/control"), 3)
        assert requests == ["/healthz"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires POSIX process groups")
@pytest.mark.parametrize("parent_exits", [False, True])
def test_real_owned_group_closes_stubborn_child(tmp_path, parent_exits):
    # A real child owns an exclusive flock; release demonstrates kernel cleanup
    # even on platforms whose init leaves a killed orphan briefly as a zombie.
    script = """
import os,sys,signal,time,fcntl
fd=os.open(sys.argv[1],os.O_CREAT|os.O_RDWR,0o600)
pid=os.fork()
if pid==0:
    signal.signal(signal.SIGTERM,signal.SIG_IGN)
    fcntl.flock(fd,fcntl.LOCK_EX)
    os.write(1,b'ready\\n')
    while True: time.sleep(1)
os.close(fd)
if sys.argv[2]=='yes': os._exit(0)
while True: time.sleep(1)
"""
    import fcntl
    lock = tmp_path / "child.lock"
    process = subprocess.Popen([sys.executable, "-c", script, str(lock),
                                "yes" if parent_exits else "no"],
                               stdout=subprocess.PIPE, start_new_session=True)
    try:
        assert process.stdout.readline() == b"ready\n"
        if parent_exits:
            time.sleep(0.05)  # deliberately do not poll/reap the exited leader
        fleet._close_transport_group(process)
        assert process.returncode is not None
        with lock.open("r+") as stream:
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
    finally:
        if process.returncode is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
        process.stdout.close()


def test_reaped_leader_never_signals_potentially_reused_group(monkeypatch):
    class Process:
        returncode = 0
    monkeypatch.setattr(os, "killpg", lambda *a: pytest.fail("unsafe group signal"))
    with pytest.raises(ConnectionError, match="already reaped"):
        fleet._close_transport_group(Process())


@pytest.mark.skipif(not Path("/usr/bin/ssh").exists(), reason="requires local OpenSSH")
def test_real_ssh_exited_group_is_reaped_without_treating_eperm_as_live():
    # -V exits locally: no network, user SSH configuration, or remote process.
    process = subprocess.Popen(["/usr/bin/ssh", "-V"], start_new_session=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        assert b"OpenSSH" in process.stderr.read()
        # Do not poll or wait. On macOS this leaves a zombie-only PGID for which
        # killpg raises EPERM even though no live process remains.
        deadline = time.monotonic() + 2
        while fleet._transport_group_live(process.pid):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        fleet._close_transport_group(process)
        assert process.returncode == 0
    finally:
        if process.returncode is None:
            process.wait(timeout=2)
        process.stderr.close()


@pytest.mark.parametrize("live", [True, False])
def test_group_permission_error_requires_independent_dead_evidence(monkeypatch, live):
    class Process:
        pid = 123
        returncode = None
        waited = False
        def wait(self, timeout):
            self.waited = True
            self.returncode = 0
    process = Process()
    def denied(*args):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(os, "killpg", denied)
    monkeypatch.setattr(fleet, "_transport_group_live", lambda pgid: live)
    if live:
        with pytest.raises(PermissionError):
            fleet._close_transport_group(process)
        assert process.waited is False
    else:
        fleet._close_transport_group(process)
        assert process.waited is True


def test_group_inventory_failure_never_reaps_owner(monkeypatch):
    class Process:
        pid = 123
        returncode = None
        def wait(self, timeout):
            pytest.fail("ownership evidence unavailable")
    def denied(*args):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(os, "killpg", denied)
    monkeypatch.setattr(fleet, "_transport_group_live", denied)
    with pytest.raises(PermissionError):
        fleet._close_transport_group(Process())


def test_verified_fresh_observations_do_not_probe_again(monkeypatch, transport):
    node, processes = transport
    clock = [0.0]
    probes = []
    monkeypatch.setattr(fleet.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(fleet, "_probe_coordinator", lambda *a: probes.append(a[2]))
    monkeypatch.setattr(fleet, "dispatch_node", lambda *a, **kw: {
        "coordinator_available": True, "observed_at_unix": time.time()})
    with fleet._ssh_session(node) as (send, status):
        for tick in (0, 60, 600):
            clock[0] = tick
            send(node, 300)
        assert probes == [300]
        assert status["connections"] == 1
        assert status["coordinator_probe"] == "observed_available"


@pytest.mark.parametrize("state", [
    {"state": "starting"},
    {"state": "unknown", "owner_alive": {"pid": 123}},
    {"coordinator_available": False},
    {"state": "unknown", "coordinator_available": True,
     "owner_alive": {"pid": 123}},
])
def test_degraded_probe_is_rate_limited_and_recovery_is_bounded(monkeypatch, transport, state):
    node, processes = transport
    clock = [0.0]
    probes = []
    dispatches = []
    monkeypatch.setattr(fleet.time, "monotonic", lambda: clock[0])
    def probe(*args):
        probes.append((clock[0], args[2]))
        if len(probes) > 1:
            raise subprocess.TimeoutExpired("diagnostic", args[2])
    def dispatch(*args, **kwargs):
        dispatches.append(clock[0])
        return state
    monkeypatch.setattr(fleet, "_probe_coordinator", probe)
    monkeypatch.setattr(fleet, "dispatch_node", dispatch)
    with fleet._ssh_session(node) as (send, status):
        for tick in (0, 60, 61, 119, 120, 359):
            clock[0] = tick
            assert send(node, 300) == state
            assert processes[0].signals == []
        assert probes == [(0, 300), (60, 60), (120, 60), (359, 1)]
        assert status["coordinator_probe"] == "degraded"
        clock[0] = 360
        with pytest.raises(ConnectionError, match="300 seconds"):
            send(node, 300)
        assert processes[0].signals == ["terminate"]
        assert dispatches[-1] == 360


@pytest.mark.parametrize("recovery", ["observation", "probe"])
def test_healthy_evidence_clears_diagnostic_failure_window(monkeypatch, transport, recovery):
    node, processes = transport
    clock = [0.0]
    probes = []
    monkeypatch.setattr(fleet.time, "monotonic", lambda: clock[0])
    def probe(*args):
        probes.append(clock[0])
        if clock[0] == 60:
            raise TimeoutError("slow shared connection")
    def dispatch(*args, **kwargs):
        if recovery == "observation" and clock[0] == 120:
            return {"coordinator_available": True, "observed_at_unix": time.time()}
        return {"state": "starting"}
    monkeypatch.setattr(fleet, "_probe_coordinator", probe)
    monkeypatch.setattr(fleet, "dispatch_node", dispatch)
    with fleet._ssh_session(node) as (send, status):
        for tick in (0, 60, 120, 360):
            clock[0] = tick
            send(node, 300)
        assert processes[0].signals == []
        assert status["connections"] == 1
        assert (120 in probes) == (recovery == "probe")


def test_diagnostic_only_uses_budget_remaining_after_dispatch(monkeypatch, transport):
    node, processes = transport
    clock = [0.0]
    budgets = []
    monkeypatch.setattr(fleet.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(fleet, "_probe_coordinator", lambda *a: budgets.append(a[2]))
    def dispatch(*args, **kwargs):
        clock[0] += 275
        return {"state": "starting"}
    monkeypatch.setattr(fleet, "dispatch_node", dispatch)
    with fleet._ssh_session(node) as (send, status):
        send(node, 300)
        assert budgets == [300, 25]


def test_probe_respects_caller_budget_without_fifteen_second_cap(monkeypatch):
    node = {"ssh": {"host": "unused", "port": 22}, "python": sys.executable,
            "coordinator_local_port": 123,
            "plan": {"coordinator_url": "http://127.0.0.1:456", "queue_sha256": "q"}}
    calls = []
    monkeypatch.setattr(fleet, "_bounded_transport", lambda *a: calls.append(a) or b"ready\n")
    fleet._probe_coordinator(node, Path("/owned/control"), 287)
    assert calls[0][1] == 287
    assert shlex.split(calls[0][0][-1])[-2] == "287"


def test_dispatch_budget_starvation_cannot_hold_degraded_master_forever(monkeypatch, transport):
    node, processes = transport
    clock = [0.0]
    probes = []
    monkeypatch.setattr(fleet.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(fleet, "_probe_coordinator", lambda *a: probes.append(clock[0]))
    def dispatch(*args, **kwargs):
        clock[0] += 300
        return {"state": "starting"}
    monkeypatch.setattr(fleet, "dispatch_node", dispatch)
    with fleet._ssh_session(node) as (send, status):
        assert send(node, 300) == {"state": "starting"}
        assert status["coordinator_probe"] == "deferred"
        with pytest.raises(ConnectionError, match="300 seconds"):
            send(node, 300)
        assert probes == [0]
        assert processes[0].signals == ["terminate"]


def test_failed_diagnostic_cannot_run_past_failure_window(monkeypatch, transport):
    node, processes = transport
    clock = [0.0]
    budgets = []
    monkeypatch.setattr(fleet.time, "monotonic", lambda: clock[0])
    def probe(*args):
        budgets.append(args[2])
        if len(budgets) > 1:
            clock[0] += args[2]
            raise TimeoutError("diagnostic exhausted budget")
    monkeypatch.setattr(fleet, "_probe_coordinator", probe)
    monkeypatch.setattr(fleet, "dispatch_node", lambda *a, **kw: {"state": "starting"})
    with fleet._ssh_session(node) as (send, status):
        send(node, 300)
        clock[0] = 60
        send(node, 300)
        assert processes[0].signals == []
        clock[0] = 359
        with pytest.raises(ConnectionError, match="300 seconds") as error:
            send(node, 300)
        assert isinstance(error.value.__cause__, TimeoutError)
        assert budgets == [300, 60, 1]
        assert processes[0].signals == ["terminate"]


@pytest.mark.parametrize("skew", [-60, 44, 60])
def test_remote_validated_running_snapshot_ignores_local_clock_skew(monkeypatch, transport, skew):
    node, processes = transport
    clock = [0.0]
    probes = []
    state = {"controller": {"state": "running", "pid": 123},
             "coordinator_available": True, "observed_at_unix": 1000 + skew}
    monkeypatch.setattr(fleet.time, "time", lambda: 1000)
    monkeypatch.setattr(fleet.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(fleet, "_probe_coordinator", lambda *a: probes.append(clock[0]))
    monkeypatch.setattr(fleet, "dispatch_node", lambda *a, **kw: state)
    with fleet._ssh_session(node) as (send, status):
        assert send(node, 300) is state
        clock[0] = 120
        assert send(node, 300) is state
        assert probes == [0]
        assert status["connections"] == 1


def test_remote_stale_snapshot_still_becomes_probe_required_owner_reply(tmp_path, monkeypatch):
    from types import SimpleNamespace

    source = tmp_path / "node"
    source.mkdir(mode=0o700)
    launcher = source / ".fleet-launcher"
    launcher.mkdir(mode=0o700)
    plan_path = tmp_path / "plan.json"
    plan = {"controller_state": str(source)}
    fleet.write_json(plan_path, plan)
    args = SimpleNamespace(node_plan=plan_path, plan_sha256=fleet.content_hash(plan),
                           runtime=None, runtime_sha256=None, control_dir=None)
    identity = {"start": "same-process"}
    record = {"pid": 123, "process_identity": identity, "started_at_unix": 100,
              "descriptor": {"plan_sha256": args.plan_sha256,
                             "plan_path": str(plan_path), "runtime": None,
                             "runtime_sha256": None, "control_dir": None}}
    fleet.write_json(launcher / "controller.json", record)
    fleet.write_json(source / "status.json", {
        "controller": {"state": "running", "pid": 123},
        "observed_at_unix": 900, "coordinator_available": True})
    monkeypatch.setattr(fleet.time, "time", lambda: 1000)
    monkeypatch.setattr(fleet, "_process_identity", lambda pid: identity)
    reply = fleet.observe_node(args, wait_s=0)
    assert reply["state"] == "unknown"
    assert fleet._owner_alive_reply(reply)
    assert fleet._needs_coordinator_probe(reply)


def test_terminal_snapshot_is_not_promoted_to_running(monkeypatch, transport):
    node, processes = transport
    state = {"controller": {"state": "stopped", "pid": 123},
             "coordinator_available": True, "observed_at_unix": 1}
    monkeypatch.setattr(fleet, "dispatch_node", lambda *a, **kw: state)
    with fleet._ssh_session(node) as (send, status):
        assert send(node, 300) is state
        assert state["controller"]["state"] == "stopped"
