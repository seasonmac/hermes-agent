"""Exercise authoritative source-to-code measurement in an isolated loader."""

from hashlib import sha256
import asyncio
import json
import os
from pathlib import Path
import py_compile
from types import SimpleNamespace

import pytest


def _sha(raw):
    return sha256(raw).hexdigest()


@pytest.fixture
def fixture_sender(tmp_path, monkeypatch, sealed_ubuntu_sender):
    from field_native_start import SENDER_PLUGIN_SHA256
    from hermes_cli.plugins import PluginManager

    home = tmp_path.resolve()
    directory = home / "plugins" / "mission-feishu-gateway"
    for folder in (home, directory.parent, directory):
        folder.mkdir(mode=0o700, exist_ok=True)
        folder.chmod(0o700)
    invocation = "12" * 16
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("INVOCATION_ID", invocation)
    monkeypatch.setattr("sys.dont_write_bytecode", True)
    files = {
        **sealed_ubuntu_sender,
        "gateway.json": json.dumps({
            "endpoint": "http://127.0.0.1:19999", "token": "isolated-fixture", "app_id": "local-fixture",
        }).encode(),
    }
    for name, body in files.items():
        path = directory / name
        path.write_bytes(body)
        path.chmod(0o600)
    (home / "config.yaml").write_text("plugins:\n  isolation: in_process\n")
    entry = directory / "__init__.py"
    assert _sha(files[entry.name]) == SENDER_PLUGIN_SHA256
    return SimpleNamespace(
        manager=PluginManager(scope_key=str(home)), home=home, entry=entry, directory=directory, invocation=invocation,
        source=files[entry.name], manifest=_sha(files["plugin.yaml"]), sender_pin=SENDER_PLUGIN_SHA256,
    )


def test_measures_exact_registered_candidate_even_with_valid_stale_bytecode(fixture_sender, monkeypatch):
    from field_loaded_sender import load_sender_proof
    from gateway.status import get_process_start_time
    from hermes_cli.plugins_manifest import parse_manifest_file
    from hermes_cli.plugins import PluginManager

    case = fixture_sender
    candidate_stat = case.entry.stat()
    stale = case.source.replace(b"Opt-in Hermes plugin", b"Old-in Hermes plugin", 1)
    assert stale != case.source and len(stale) == len(case.source)
    case.entry.write_bytes(stale)
    os.utime(case.entry, ns=(candidate_stat.st_atime_ns, candidate_stat.st_mtime_ns))
    cache = Path(py_compile.compile(str(case.entry), doraise=True,
                                    invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP))
    case.entry.write_bytes(case.source)
    os.utime(case.entry, ns=(candidate_stat.st_atime_ns, candidate_stat.st_mtime_ns))
    manifest = parse_manifest_file(case.directory / "plugin.yaml", case.directory, "user", "")
    stock = PluginManager(scope_key=str(case.home))
    stock._load_plugin(manifest)
    assert stock._plugins[manifest.key].module.__doc__.startswith("Old-in")
    stock_before = stock.list_plugins()
    stock.unload()
    (case.directory / "gateway.sqlite").unlink()

    from urllib.request import OpenerDirector
    monkeypatch.setattr(OpenerDirector, "open", lambda *args, **kwargs: pytest.fail("fixture made a network request"))
    observe = load_sender_proof(case.manager, source_sha256=case.sender_pin, manifest_sha256=case.manifest)
    assert case.manager.list_plugins() == stock_before
    assert case.manager._plugins[manifest.key].module.__doc__.startswith("Opt-in")
    assert len(case.manager.get_platform_handler_factories("feishu")) == 1
    assert cache.is_file()
    nonce = "34" * 32
    proof = observe(nonce=nonce)
    assert proof["scope"] == "isolated_source_to_code"
    assert proof["method"] == "plugin.e3-loader-observer.receipt"
    assert proof["nonce"] == nonce
    assert proof["source_sha256"] == case.sender_pin
    assert proof["manifest_sha256"] == case.manifest
    assert proof["origin_sha256"] == _sha(str(case.entry).encode())
    assert proof["profile_sha256"] == _sha(str(case.home).encode())
    assert proof["process"] == {
        "pid": os.getpid(), "start_time": get_process_start_time(os.getpid()),
        "invocation_sha256": _sha(case.invocation.encode()),
    }
    assert observe(nonce="56" * 32)["load_id"] == proof["load_id"]
    with monkeypatch.context() as drift:
        drift.setenv("INVOCATION_ID", "78" * 16)
        with pytest.raises(ValueError, match="original invocation"):
            observe(nonce=nonce)
    assert case.manager.unload("mission-feishu-gateway")
    with pytest.raises(ValueError, match="no longer registered"):
        observe(nonce=nonce)
    case.manager._load_plugin(manifest)
    with pytest.raises(ValueError, match="no longer registered"):
        observe(nonce=nonce)


@pytest.mark.parametrize("damage,reason", [
    ("changed-source", "sealed source"),
    ("changed-manifest", "sealed manifest"),
    ("runtime-journal", "isolated profile"),
])
def test_refuses_unmeasured_source_manifest_and_existing_runtime(fixture_sender, damage, reason):
    from field_loaded_sender import load_sender_proof

    case = fixture_sender
    if damage == "changed-source":
        case.entry.write_bytes(case.source + b"\n")
    elif damage == "changed-manifest":
        (case.directory / "plugin.yaml").write_bytes(b"name: mission-feishu-gateway\n")
    else:
        (case.directory / "gateway.sqlite").write_bytes(b"preserved original runtime")
    with pytest.raises(ValueError, match=reason):
        load_sender_proof(case.manager, source_sha256=case.sender_pin, manifest_sha256=case.manifest)
    assert not case.manager.get_platform_handler_factories("feishu")


def test_existing_plugin_rpc_can_gate_the_local_measurement(fixture_sender):
    from field_loaded_sender import RECEIPT_METHOD, load_sender_proof
    from gateway.session_plugin_rpc import RuntimeStoreError, call_plugin_rpc
    from hermes_cli.plugins import PluginContext, PluginManifest

    case = fixture_sender
    observe = load_sender_proof(case.manager, source_sha256=case.sender_pin, manifest_sha256=case.manifest)
    context = PluginContext(PluginManifest(name="e3-loader-observer"), case.manager)

    def receipt(params, *, session_id=None):
        assert session_id is None
        assert params.keys() == {"nonce"}
        return observe(nonce=params["nonce"])

    context.register_rpc("receipt", receipt)
    handler = case.manager._plugin_rpc_methods[RECEIPT_METHOD]
    connection = SimpleNamespace(authority=SimpleNamespace(retired=False), actor=SimpleNamespace(capabilities={"session:read"}))
    ref = SimpleNamespace(session_id=None)
    params = {"nonce": "78" * 32}
    with pytest.raises(RuntimeStoreError, match="permission_denied"):
        asyncio.run(call_plugin_rpc(connection, ref, RECEIPT_METHOD, handler, params))
    connection.actor.capabilities.add("session:control")
    result = asyncio.run(call_plugin_rpc(connection, ref, RECEIPT_METHOD, handler, params))
    assert result["nonce"] == params["nonce"] and result["source_sha256"] == case.sender_pin
