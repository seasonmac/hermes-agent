"""Local operator fixtures for the one original Ubuntu projection."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from field_admission import _canonical, _write, load_prepared
from test_field_native_start import fixture


def _write_private(path, obj):
    if path.exists():
        path.chmod(0o600)
    raw = _canonical(obj)
    path.write_bytes(raw)
    path.chmod(0o400)
    return hashlib.sha256(raw).hexdigest()


def local_operator(tmp_path, monkeypatch):
    from field_native_start import _sender_inputs

    args, _, _, config, policy = fixture(tmp_path, monkeypatch)
    from private_feishu_service import PrivateBridge

    scratch = args["scratch"]
    frozen, protocol = load_prepared(scratch, args["plan_sha256"])
    window = frozen["windows"][0]
    template_file = scratch / "A" / "template.json"
    template = json.loads(template_file.read_bytes())
    route = {"ssh": "fixture@ubuntu.test", "python": "/fixture/venv/bin/python", "repo": "/fixture/hermes-agent"}
    template["nodes"]["ubuntu"].update(route)
    window["template_sha256"] = _write_private(template_file, template)
    plan_pin = _write_private(scratch / "plan.json", frozen)
    binding_path, _ = args["sender_deployment"]
    binding = json.loads(binding_path.read_bytes())
    binding["field_plan_sha256"] = plan_pin
    sender_deployment = binding_path, _write_private(binding_path, binding)
    sender = _sender_inputs(sender_deployment, plan_pin, args["activation_plan"][1])
    scope = window["approval_scope_sha256"]
    _write(scratch / "A" / "launch-started", (scope + "\n").encode())
    projection = PrivateBridge(config, policy).prepare_start(window["mission"], protocol["goal"])
    bound = dict(scratch=scratch, plan_sha256=plan_pin, label="A", activation_plan=args["activation_plan"],
                 sender_deployment=sender_deployment)
    return bound, sender, projection, route


def test_bound_operator_sends_exact_projection_once_on_the_frozen_ssh_route(tmp_path, monkeypatch):
    from field_sender_operator import bind_sender, SenderAmbiguity

    bound, sender, projection, route = local_operator(tmp_path, monkeypatch)
    ack = dict(projection_id=projection["uuid"], native_message="om_fixture", recorded=1)
    attempts = []

    def run(argv, *, input, capture_output, timeout):
        attempts.append(argv)
        assert capture_output is True and timeout == 75
        assert argv[-2] == route["ssh"]
        assert "-T" in argv and "StrictHostKeyChecking=yes" in argv and "ForwardAgent=no" in argv
        assert shlex.split(argv[-1])[:4] == [route["python"], "-I", "-B", "-c"]
        request = json.loads(input)
        assert request == {"selector": sender, "projection": projection, "repo": route["repo"]}
        return subprocess.CompletedProcess(argv, 0, stdout=_canonical(ack) + b"\n", stderr=b"")

    invoke = bind_sender(**bound, run=run)
    with pytest.raises(ValueError, match="selector"):
        invoke(projection, sender=dict(sender, deployment_sha256="0" * 64))
    with pytest.raises(ValueError, match="projection"):
        invoke(dict(projection, text=projection["text"] + "\nchanged"), sender=sender)
    marker = bound["scratch"] / "A" / "launch-started"
    original_marker = marker.read_bytes()
    marker.unlink()
    with pytest.raises(ValueError):
        invoke(projection, sender=sender)
    _write(marker, original_marker)
    assert not attempts
    assert invoke(projection, sender=sender) == ack
    with pytest.raises(SenderAmbiguity, match="reconcil"):
        invoke(projection, sender=sender)
    assert len(attempts) == 1


def test_process_timeout_is_ambiguous_and_never_reinvokes_ssh(tmp_path, monkeypatch):
    from field_sender_operator import bind_sender, SenderAmbiguity

    bound, sender, projection, _ = local_operator(tmp_path, monkeypatch)
    attempts = []

    def timeout(argv, **kwargs):
        attempts.append(argv)
        raise subprocess.TimeoutExpired(argv, 75, output=b"private fixture diagnostics")

    invoke = bind_sender(**bound, run=timeout)
    for _ in range(2):
        with pytest.raises(SenderAmbiguity, match="reconcil") as captured:
            invoke(projection, sender=sender)
        assert "private fixture" not in str(captured.value)
    assert len(attempts) == 1


def test_controlled_operator_requires_a_complete_independently_sealed_fence(tmp_path, monkeypatch):
    from field_native_start import _activation_inputs, _private_config, _sender_inputs
    from field_sender_operator import bind_sender

    bound, _, projection, route = local_operator(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="sender fence"):
        bind_sender(**bound, require_sender_fence=True)
    deployment, _ = bound["sender_deployment"]
    record = json.loads(deployment.read_bytes())
    fence = {"scope_path": "/fixture/owner/scope.json", "scope_sha256": "a" * 64,
             "helper_path": "/fixture/owner/field_ubuntu_sender_fence.py", "helper_sha256": "b" * 64}
    record["sender_fence"] = fence
    bound["sender_deployment"] = deployment, _write_private(deployment, record)
    with pytest.raises(ValueError, match="sender fence"):
        bind_sender(**bound)
    fence["ready_sha256"] = "c" * 64
    record["sender_fence_sha256"] = "d" * 64
    bound["sender_deployment"] = deployment, _write_private(deployment, record)
    with pytest.raises(ValueError, match="sealed maintenance receipt"):
        bind_sender(**bound)
    record["sender_fence_sha256"] = fence["scope_sha256"]
    bound["sender_deployment"] = deployment, _write_private(deployment, record)
    sender = _sender_inputs(bound["sender_deployment"], bound["plan_sha256"], bound["activation_plan"][1])
    ack = dict(projection_id=projection["uuid"], native_message="om_fixture", recorded=1)

    def run(argv, *, input, capture_output, timeout):
        assert argv[-2] == route["ssh"] and capture_output
        request = json.loads(input)
        assert request["selector"] == sender and request["projection"] == projection
        assert request["repo"] == route["repo"] and request["receiving_app_id"]
        if timeout == 75:
            assert request["mode"] == "send-with-fence" and request["sender_fence"] == fence
        else:
            assert timeout == 30 and request["mode"] == "read-original-ack" and "sender_fence" not in request
        return subprocess.CompletedProcess(argv, 0, stdout=_canonical(ack) + b"\n")

    assert bind_sender(**bound, run=run, require_sender_fence=True)(projection, sender=sender) == ack
    plan, _ = load_prepared(bound["scratch"], bound["plan_sha256"])
    cfg = _private_config(*_activation_inputs(plan, bound["activation_plan"])["roster"])
    roster = [cfg["lead"], {name: {key: val for key, val in row.items() if key != "token"}
                           for name, row in cfg["nodes"].items()}]
    resolver = bind_sender(**bound, run=run, require_sender_fence=True, read_only=True)
    readback = resolver(
        projection=projection, native_message=ack["native_message"], field_plan_sha256=bound["plan_sha256"],
        roster_sha256=hashlib.sha256(_canonical(roster)).hexdigest(),
        sender_deployment_sha256=bound["sender_deployment"][1],
    )
    assert readback.native_message == ack["native_message"]


def test_bound_readback_requires_frozen_route_and_returns_recorded_sender_proof(tmp_path, monkeypatch):
    from field_native_start import _activation_inputs, _private_config
    from field_sender_operator import bind_sender
    from private_field_admission import OriginalSenderAck

    bound, sender, projection, route = local_operator(tmp_path, monkeypatch)
    plan, _ = load_prepared(bound["scratch"], bound["plan_sha256"])
    config = _private_config(*_activation_inputs(plan, bound["activation_plan"])["roster"])
    roster = [config["lead"], {name: {key: val for key, val in row.items() if key != "token"}
                              for name, row in config["nodes"].items()}]
    authorization = dict(field_plan_sha256=bound["plan_sha256"],
                         roster_sha256=hashlib.sha256(_canonical(roster)).hexdigest(),
                         sender_deployment_sha256=bound["sender_deployment"][1])
    reads = []

    def run(argv, *, input, capture_output, timeout):
        request = json.loads(input)
        assert argv[-2] == route["ssh"] and capture_output and timeout == 30
        assert request == {"selector": sender, "projection": projection, "repo": route["repo"],
                           "mode": "read-original-ack", "receiving_app_id": config["nodes"]["ubuntu"]["app_id"]}
        reads.append(request)
        ack = {"projection_id": projection["uuid"], "native_message": "om_fixture", "recorded": 1}
        return subprocess.CompletedProcess(argv, 0, stdout=_canonical(ack) + b"\n")

    resolve = bind_sender(**bound, run=run, read_only=True)
    with pytest.raises(ValueError, match="authorized window"):
        resolve(projection=projection, native_message=None, **dict(authorization, roster_sha256="0" * 64))
    assert not reads
    assert resolve(projection=projection, native_message=None, **authorization) == OriginalSenderAck(
        projection=projection, native_message="om_fixture", recorded=1, **authorization,
    )
    assert len(reads) == 1


@pytest.mark.parametrize("scenario", ["verified", "pre-invocation", "post-invocation", "post-connection", "journal-ack",
                                     "journal-body", "plugin-drift", "journal-drift", "old-writer",
                                     "read-only", "read-unrecorded", "read-other-app", "read-body-drift",
                                     "fenced", "fenced-ex", "fenced-pin", "fenced-readiness",
                                     "fenced-missing-marker", "fenced-paused", "fenced-child-lifetime"])
def test_remote_operator_proves_writer_on_both_sides_and_reads_original_journal(tmp_path, scenario):
    from field_sender_operator import PEER

    namespace = {"__name__": "isolated_peer"}
    exec(PEER, namespace)
    profile = tmp_path / "profile"
    directory = profile / "plugins" / "mission-feishu-gateway"
    directory.mkdir(parents=True, mode=0o700)
    plugin = directory / "__init__.py"
    plugin.write_bytes(b"# isolated CLI fixture\n")
    plugin.chmod(0o400)
    _write_private(directory / "gateway.json", {"chat_id": "oc_fixture", "peer_open_id": "ou_fixture", "app_id": "cli_fixture"})
    (profile / ".env").write_text("fixture only")
    (profile / ".env").chmod(0o600)
    db_path = directory / "gateway.sqlite"
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("CREATE TABLE outbox(id TEXT PRIMARY KEY,projection TEXT,first_send REAL,native_message TEXT,recorded INT)")
    db_path.chmod(0o600)
    invocation = "3" * 32
    active = {"pid": 202, "invocation_sha256": hashlib.sha256(invocation.encode()).hexdigest()}
    previous = {"pid": 101, "invocation_sha256": "1" * 64}
    cli = dict(plugin_path=str(plugin), plugin_sha256=hashlib.sha256(plugin.read_bytes()).hexdigest(),
               journal_directory=str(directory))
    selector = dict(deployment_sha256="c" * 64, node="ubuntu", service="hermes-gateway.service",
                    previous_process=previous, active_process=active, cli=cli)
    projection_id = "00000000-0000-0000-0000-000000000001"
    projection = dict(projection_id=projection_id, uuid=projection_id, chat_id="oc_fixture",
                      mention_id="ou_fixture", text=f"[MissionBridge {projection_id}]\n【测试】one fixture")
    ack = {"projection_id": projection_id, "native_message": "om_fixture", "recorded": 1}
    order = []
    keepers = []
    read_only = scenario.startswith("read-")
    fenced = scenario.startswith("fenced")
    scope = scope_pin = lock = None
    if fenced:
        import field_ubuntu_sender_fence as native_fence
        from field_ubuntu_sender_fence import hold_sender_fence, LOCK_NAME

        config_path = directory / "gateway.json"
        config_path.chmod(0o600)
        lock = directory / LOCK_NAME
        lock.touch(mode=0o600)
        support = tmp_path / "operator"
        support.mkdir(mode=0o700)
        scope = support / "scope.json"
        stat_pair = lambda path: [path.stat().st_dev, path.stat().st_ino]
        scope_pin = _write_private(scope, {
            "schema": "hermes-e3-ubuntu-sender-fence-v1", "uid": os.geteuid(), "profile": str(profile),
            "app_sha256": hashlib.sha256(b"cli_fixture").hexdigest(),
            "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
            "journal_identity": stat_pair(db_path), "lock_identity": stat_pair(lock),
        })
        helper = support / "field_ubuntu_sender_fence.py"
        helper.write_bytes(Path(native_fence.__file__).read_bytes())
        helper.chmod(0o400)
        if scenario != "fenced-missing-marker":
            with hold_sender_fence((scope, scope_pin), mode="maintenance") as lease:
                lease.pause_sender("5" * 64)
                if scenario != "fenced-paused":
                    lease.resume_sender("5" * 64, "3" * 64)
    if read_only:
        namespace["fence_helpers"] = lambda _: pytest.fail("original ACK must not load a sender fence")
        (profile / ".env").unlink()
        with sqlite3.connect(db_path) as db:
            obj = dict(projection, text="changed") if scenario == "read-body-drift" else projection
            db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)",
                       (projection_id, json.dumps(obj), 900, ack["native_message"], int(scenario != "read-unrecorded")))

    def run(argv, **kwargs):
        if argv[0].endswith("systemctl"):
            order.append("status")
            assert argv[-1] == "hermes-gateway.service"
            broken = scenario == "pre-invocation" or (scenario == "post-invocation" and "cli" in order)
            systemd = "\n".join(["ActiveState=active", "SubState=running", "MainPID=202",
                                f"InvocationID={'4' * 32 if broken else invocation}"])
            return subprocess.CompletedProcess(argv, 0, stdout=systemd.encode(), stderr=b"")
        assert not read_only, "original ACK readback must not run the sending CLI"
        order.append("cli")
        assert argv[-2:] == ["project-prepared", "/dev/stdin"]
        assert json.loads(kwargs["input"]) == projection
        assert kwargs["env"]["FEISHU_APP_ID"] == "cli_fixture"
        if fenced:
            fd, = kwargs["pass_fds"]
            assert json.loads(argv[-3]) == {"fd": fd, "scope": request["sender_fence"]}
            assert os.path.samestat(os.fstat(fd), lock.stat())
            with pytest.raises(BlockingIOError), hold_sender_fence((scope, scope_pin), mode="maintenance"):
                pytest.fail("maintenance acquired the running child's lock")
            child = subprocess.run(
                [sys.executable, "-I", "-B", "-c", "import os,sys; os.fstat(int(sys.argv[1]))", str(fd)],
                capture_output=True, pass_fds=(fd,), timeout=5,
            )
            assert child.returncode == 0, child.stderr
            if scenario == "fenced-child-lifetime":
                keepers.append(subprocess.Popen(
                    [sys.executable, "-I", "-B", "-c",
                     "import os,sys; os.fstat(int(sys.argv[1])); sys.stdin.buffer.read(1)", str(fd)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=(fd,),
                ))
        with closing(sqlite3.connect(db_path)) as db:
            obj = dict(projection, text="changed") if scenario == "journal-body" else projection
            native_id = "om_other" if scenario == "journal-ack" else ack["native_message"]
            db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (projection_id, json.dumps(obj), 900, native_id, 1))
            db.commit()
        if scenario == "plugin-drift":
            plugin.chmod(0o600)
            plugin.write_bytes(b"changed")
        if scenario == "journal-drift":
            replacement = directory / "other.sqlite"
            replacement.write_bytes(db_path.read_bytes())
            replacement.chmod(0o600)
            replacement.replace(db_path)
        return subprocess.CompletedProcess(argv, 0, stdout=_canonical(ack) + b"\n", stderr=b"")

    def read_status(path):
        assert path == profile / "gateway_state.json"
        state = "disconnected" if scenario == "post-connection" and "cli" in order else "connected"
        return dict(pid=202, start_time=1200, gateway_state="running",
                    platforms={"feishu": {"state": state, "writer_pid": 202, "writer_start_time": 1200}})

    status = SimpleNamespace(read_runtime_status=read_status, runtime_status_is_stale=lambda _: False,
                             get_runtime_status_running_pid=lambda snapshot, expected_home: snapshot["pid"])
    request = {"selector": selector, "projection": projection, "repo": str(tmp_path)}
    if read_only:
        request.update(mode="read-original-ack", receiving_app_id="cli_other" if scenario == "read-other-app" else "cli_fixture")
    if fenced:
        request.update(mode="send-with-fence", receiving_app_id="cli_fixture", sender_fence={
            "scope_path": str(scope), "scope_sha256": scope_pin, "helper_path": str(helper),
            "helper_sha256": "9" * 64 if scenario == "fenced-pin" else hashlib.sha256(helper.read_bytes()).hexdigest(),
            "ready_sha256": ("4" if scenario == "fenced-readiness" else "3") * 64,
        })

    def read_credentials(_):
        if read_only:
            pytest.fail("readback must not load credentials")
        if fenced:
            order.append("credentials")
            with pytest.raises(BlockingIOError), hold_sender_fence((scope, scope_pin), mode="maintenance"):
                pytest.fail("credentials were read before the sender lock")
        return {"FEISHU_APP_ID": "cli_fixture", "FEISHU_APP_SECRET": "fixture"}

    def invoke():
        return namespace["invoke"](request, run=run, status=status,
                                    prior_alive=lambda pid: scenario == "old-writer",
                                    credentials=read_credentials)

    if scenario == "verified":
        assert invoke() == ack and order == ["status", "cli", "status"]
    elif scenario in {"fenced", "fenced-child-lifetime"}:
        assert invoke() == ack
        assert order == ["credentials", "status", "cli", "status"]
        if keepers:
            keeper, = keepers
            try:
                with pytest.raises(BlockingIOError), hold_sender_fence((scope, scope_pin), mode="maintenance"):
                    pytest.fail("peer returned before its child released the inherited lock")
            finally:
                keeper.communicate(input=b" ", timeout=5)
            assert keeper.returncode == 0
            with hold_sender_fence((scope, scope_pin), mode="maintenance"):
                pass
    elif scenario == "fenced-ex":
        with hold_sender_fence((scope, scope_pin), mode="maintenance"):
            with pytest.raises((ValueError, BlockingIOError)):
                invoke()
        assert not order
    elif fenced:
        with pytest.raises(ValueError):
            invoke()
        assert not order
    elif read_only:
        before = db_path.read_bytes()
        if scenario == "read-only":
            assert invoke() == ack and order == ["status", "status"]
        else:
            with pytest.raises(ValueError):
                invoke()
        assert db_path.read_bytes() == before
    else:
        with pytest.raises(ValueError):
            invoke()
        assert order.count("cli") == (0 if scenario in {"pre-invocation", "old-writer"} else 1)


def test_peer_runs_only_the_fingerprinted_cli_bytes(tmp_path):
    from field_sender_operator import PEER

    namespace = {"__name__": "isolated_peer"}
    exec(PEER, namespace)
    plugin = (tmp_path / "__init__.py").resolve()
    program = b"import json, sys\nprint(json.dumps([__file__, sys.argv, sys.stdin.read()]))\n"
    plugin.write_bytes(program)
    command = [sys.executable, "-I", "-B", "-c", namespace["CLI"], str(plugin),
               hashlib.sha256(program).hexdigest(), "null", "project-prepared", "/dev/stdin"]
    result = subprocess.run(command, input=b"fixture", capture_output=True, timeout=5, check=True)
    assert json.loads(result.stdout) == [str(plugin), [str(plugin), "project-prepared", "/dev/stdin"], "fixture"]
    plugin.write_bytes(program + b"raise SystemExit(0)\n")
    changed = subprocess.run(command, input=b"fixture", capture_output=True, timeout=5, check=False)
    assert changed.returncode != 0 and not changed.stdout


def test_isolated_peer_loads_approved_helper_instead_of_a_workdir_module(tmp_path):
    from field_sender_operator import PEER
    import field_ubuntu_sender_fence as native_fence

    support = tmp_path.resolve() / "approved"
    support.mkdir(mode=0o700)
    native = Path(native_fence.__file__).resolve()
    installed = support / native.name
    installed.write_bytes(native.read_bytes())
    installed.chmod(0o400)

    fake = tmp_path / "workdir"
    fake.mkdir(mode=0o700)
    for name in (native.name, "field_resident_stage.py"):
        (fake / name).write_text("raise RuntimeError('wrong working directory module')\n")
    reference = {
        "scope_path": str(support / "scope.json"), "scope_sha256": "a" * 64,
        "helper_path": str(installed), "helper_sha256": hashlib.sha256(native.read_bytes()).hexdigest(),
        "ready_sha256": "b" * 64,
    }
    probe = '''
import json, sys
sys.path[:0] = sys.argv[1:3]
request = json.load(sys.stdin)
peer = {"__name__": "isolated_peer"}
exec(request["peer"], peer)
helper, reference = peer["fence_helpers"](request["reference"])
assert helper.__file__ == request["reference"]["helper_path"]
assert callable(helper.hold_sender_fence) and str(reference[0]) == request["reference"]["scope_path"]
'''
    repository = Path(__file__).resolve().parents[5]
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", probe, str(repository), str(native.parent)],
        cwd=fake, env={**os.environ, "PYTHONPATH": str(fake)},
        input=_canonical({"peer": PEER, "reference": reference}), capture_output=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
