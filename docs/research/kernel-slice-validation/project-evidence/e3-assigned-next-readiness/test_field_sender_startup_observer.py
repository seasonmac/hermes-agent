"""Exercise the startup adapter with the normal loader and plugin RPC."""

import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import py_compile
import subprocess
import sys
from types import SimpleNamespace

import pytest

from test_field_loaded_sender import fixture_sender


def _sha(raw):
    return sha256(raw).hexdigest()


def _approve(case, **overrides):
    from field_sender_startup_observer import __file__ as observer_path

    doc = dict(schema="hermes-e3-sender-startup-observer-v1", approved=True,
               operation="observe_e3_ubuntu_sender_startup", service="hermes-gateway.service", uid=os.getuid(),
               profile=str(case.home), unit_sha256=_sha(b"fixture unit"), source_sha256=case.sender_pin,
               manifest_sha256=case.manifest, observer_sha256=_sha(Path(observer_path).read_bytes()))
    doc.update(overrides)
    approval = case.home / "fixture-approval.json"
    raw = json.dumps(doc, sort_keys=True).encode()
    approval.write_bytes(raw)
    approval.chmod(0o400)
    return approval, _sha(raw), doc


def _normal_manager(case, monkeypatch):
    import hermes_cli.plugins as plugins

    monkeypatch.setattr(plugins, "_plugin_managers_by_home", {case.home: case.manager})
    monkeypatch.setattr(plugins, "_plugin_manager", case.manager)
    assert plugins.get_plugin_manager() is case.manager
    return plugins.parse_manifest_file(case.directory / "plugin.yaml", case.directory, "user", "")


def test_normal_loaded_candidate_proves_original_running_process(fixture_sender, monkeypatch):
    from field_loaded_sender import _process
    import field_sender_startup_observer as adapter
    from gateway.session_plugin_rpc import RuntimeStoreError, call_plugin_rpc, resolve_plugin_rpc
    import hermes_cli.plugins as plugins
    from urllib.request import OpenerDirector

    case = fixture_sender
    manifest = _normal_manager(case, monkeypatch)
    (case.home / "config.yaml").write_text("plugins:\n  isolation: in_process\n  enabled: [mission-feishu-gateway]\n")
    monkeypatch.setattr(plugins, "get_bundled_plugins_dir", lambda: case.home / "empty-bundled")
    monkeypatch.setattr(case.manager, "_scan_entry_points", lambda: [])
    path, pin, grant = _approve(case)
    installed = case.entry.stat()
    old = case.source.replace(b"Opt-in Hermes plugin", b"Old-in Hermes plugin", 1)
    assert old != case.source and len(old) == len(case.source)
    case.entry.write_bytes(old)
    os.utime(case.entry, ns=(installed.st_atime_ns, installed.st_mtime_ns))
    py_compile.compile(str(case.entry), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    case.entry.write_bytes(case.source)
    os.utime(case.entry, ns=(installed.st_atime_ns, installed.st_mtime_ns))
    process = _process()
    unit = dict(state="running", process=process, unit_sha256=grant["unit_sha256"], uid=os.getuid())
    monkeypatch.setattr(adapter, "observe_unit", lambda: dict(unit))
    monkeypatch.setattr(OpenerDirector, "open", lambda *args, **kwargs: pytest.fail("unexpected network request"))
    nonce = "36" * 32
    role = SimpleNamespace(capabilities={"session:read"})
    connection = SimpleNamespace(actor=role, authority=SimpleNamespace(retired=False))
    ref = SimpleNamespace(session_id=None)

    with adapter.approved_sender_startup((path, pin)):
        handler = case.manager._plugin_rpc_methods[adapter.RECEIPT_METHOD]
        with pytest.raises(ValueError, match="measured sender"):
            handler({"nonce": nonce}, session_id=None)
        with pytest.raises(RuntimeStoreError, match="permission_denied"):
            asyncio.run(call_plugin_rpc(connection, ref, adapter.RECEIPT_METHOD, handler, {"nonce": nonce}))
        case.manager.discover_and_load()
        assert case.manager._plugins["mission-feishu-gateway"].module.__doc__.startswith("Opt-in")
        assert asyncio.run(resolve_plugin_rpc(connection, adapter.RECEIPT_METHOD)) is handler
        role.capabilities.add("session:control")
        receipt = asyncio.run(call_plugin_rpc(connection, ref, adapter.RECEIPT_METHOD, handler, {"nonce": nonce}))
        assert receipt["loaded_plugin_sha256"] == case.sender_pin and receipt["source_cache_safe"] is True
        assert receipt["nonce"] == nonce and receipt["approval_sha256"] == pin
        assert receipt["process"] == process and receipt["unit_sha256"] == grant["unit_sha256"]
        assert receipt["profile_sha256"] == _sha(str(case.home).encode())

        unit["unit_sha256"] = _sha(b"changed unit")
        with pytest.raises(ValueError, match="current systemd process"):
            handler({"nonce": nonce}, session_id=None)
        unit["unit_sha256"] = grant["unit_sha256"]
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
        token = set_hermes_home_override(str(case.home / "other-profile"))
        try:
            with pytest.raises(ValueError, match="different profile"):
                handler({"nonce": nonce}, session_id=None)
        finally:
            reset_hermes_home_override(token)
        unit["state"] = "stopped"
        with pytest.raises(ValueError, match="current systemd process"):
            handler({"nonce": nonce}, session_id=None)
        unit["state"] = "running"
        assert case.manager.unload("mission-feishu-gateway")
        with pytest.raises(ValueError, match="measured sender"):
            handler({"nonce": nonce}, session_id=None)
        case.manager._load_plugin(manifest)
        with pytest.raises(ValueError, match="measured sender"):
            handler({"nonce": nonce}, session_id=None)

    assert adapter.RECEIPT_METHOD not in case.manager._plugin_rpc_methods
    with pytest.raises(ValueError, match="observer is no longer registered"):
        handler({"nonce": nonce}, session_id=None)
    assert case.manager._plugins["mission-feishu-gateway"].enabled


@pytest.mark.parametrize("damage,error", [
    ("approval", "approval"), ("unbound", "pinned approval"), ("profile", "launch profile"), ("manifest", "sealed manifest"),
    ("loaded", "before profile plugin discovery"), ("source", "sealed source"),
])
def test_startup_refuses_drift_without_installing_observer(fixture_sender, monkeypatch, damage, error):
    import field_sender_startup_observer as adapter

    case = fixture_sender
    manifest = _normal_manager(case, monkeypatch)
    path, pin, _ = _approve(
        case, **({"profile": str(case.home / "other")} if damage == "profile" else
                 {"approved": False} if damage == "approval" else {}),
    )
    if damage == "loaded":
        case.manager._load_plugin(manifest)
    elif damage == "unbound":
        pin = None
    elif damage == "manifest":
        (case.directory / "plugin.yaml").write_bytes(b"changed manifest")
    elif damage == "source":
        case.entry.write_bytes(case.source + b"\n")
    gateway_path = case.directory / "gateway.sqlite"
    baseline = gateway_path.read_bytes() if gateway_path.exists() else None
    with pytest.raises(ValueError, match=error), adapter.approved_sender_startup((path, pin)):
        pytest.fail("invalid scope yielded")
    assert adapter.RECEIPT_METHOD not in case.manager._plugin_rpc_methods
    assert (gateway_path.read_bytes() if gateway_path.exists() else None) == baseline


def test_startup_entry_leaves_stop_to_the_stock_maintenance_command(fixture_sender, monkeypatch):
    from field_sender_startup_observer import RECEIPT_METHOD, run_approved_gateway

    case = fixture_sender
    _normal_manager(case, monkeypatch)
    monkeypatch.setattr("sys.argv", ["hermes", "gateway", "stop"])
    with pytest.raises(ValueError, match="normal Gateway run command"):
        run_approved_gateway(None)
    assert RECEIPT_METHOD not in case.manager._plugin_rpc_methods
    assert not (case.directory / "gateway.sqlite").exists()


def test_prepared_gateway_keeps_runtime_exception_and_releases_observer(fixture_sender, monkeypatch):
    from field_sender_startup_observer import RECEIPT_METHOD, approved_gateway_main

    case = fixture_sender
    _normal_manager(case, monkeypatch)
    approval, pin, _ = _approve(case)
    monkeypatch.setattr("sys.argv", ["hermes", "gateway", "run"])
    monkeypatch.setattr("gateway.status._read_process_cmdline", lambda _pid: "hermes gateway run")
    failure = ValueError("normal gateway runtime exception")

    def main():
        assert RECEIPT_METHOD in case.manager._plugin_rpc_methods
        raise failure

    monkeypatch.setitem(sys.modules, "hermes_cli.main", SimpleNamespace(main=main))
    with pytest.raises(ValueError) as raised, approved_gateway_main((approval, pin)) as entry:
        assert entry is main
        entry()
    assert raised.value is failure
    assert RECEIPT_METHOD not in case.manager._plugin_rpc_methods


def test_approved_console_entry_passes_stock_process_identity(fixture_sender):
    case = fixture_sender
    approval, pin, _ = _approve(case)
    launcher = case.home / "hermes"
    launcher.write_text("""
import os
import sys
from types import ModuleType
sys.path[:0] = [os.environ["E3_FIXTURE_OPERATOR"], os.environ["E3_FIXTURE_REPO"]]
from field_sender_startup_observer import RECEIPT_METHOD, run_approved_gateway
from hermes_cli.plugins import get_plugin_manager

def cli_boundary():
    assert sys.argv[1:] == ["gateway", "run"]
    assert RECEIPT_METHOD in get_plugin_manager()._plugin_rpc_methods
    return "observed normal gateway argv"

cli = ModuleType("hermes_cli.main")
cli.main = cli_boundary
sys.modules[cli.__name__] = cli
result = run_approved_gateway((os.environ["E3_FIXTURE_APPROVAL"], os.environ["E3_FIXTURE_PIN"]))
assert RECEIPT_METHOD not in get_plugin_manager()._plugin_rpc_methods
print(result)
""")
    operator = Path(__file__).resolve().parent
    values = dict(
        E3_FIXTURE_OPERATOR=str(operator), E3_FIXTURE_REPO=str(operator.parents[4]),
        E3_FIXTURE_APPROVAL=str(approval), E3_FIXTURE_PIN=pin,
    )
    run = subprocess.run([sys.executable, "-I", "-B", str(launcher), "gateway", "run"],
                         cwd=case.home, env=dict(os.environ, **values),
                         capture_output=True, text=True, timeout=10)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "observed normal gateway argv"
    assert not (case.directory / "gateway.sqlite").exists()
