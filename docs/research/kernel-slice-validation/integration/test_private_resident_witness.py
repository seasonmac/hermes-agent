"""Prove the owner witness through the frozen service's real loopback entry point."""

from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import runpy
import socket
import sqlite3
import subprocess
import sys
from threading import Event
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile

import psutil
import pytest

from collab_runtime.store import canonical, digest
from test_private_feishu_service import setup


HERE = Path(__file__).resolve().parent
KIT = HERE.parent / "reproducibility"
BASE = KIT / "releases/4f21b4e6"
OVERLAY = ("private_feishu_service.py", "private_field_admission.py", "private_resident_witness.py")
CHALLENGE = "0123456789abcdef" * 4
REQUEST_DOMAIN = b"hermes-resident-witness-request-v1\x00"
RESPONSE_DOMAIN = b"hermes-resident-witness-response-v1\x00"


def _pin(raw):
    return hashlib.sha256(raw).hexdigest()


def _proof(token, domain, value):
    return hmac.digest(token.encode(), domain + canonical(value).encode(), "sha256").hex()


def _write_private(path, value):
    raw = (json.dumps(value, indent=2) + "\n").encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return _pin(raw)


@contextmanager
def _frozen_package(path):
    lock = json.loads((BASE / "source-lock.json").read_bytes())
    with ZipFile(BASE / lock["source_archive"]) as archive:
        files = {value["package_path"]: archive.read(key) for key, value in lock["files"].items()}
    for name in OVERLAY:
        if (HERE / name).exists():
            files[name] = (HERE / name).read_bytes()
    for name, raw in files.items():
        item = path / name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(raw)
        item.chmod(0o444)
    directories = [path, *(item for item in path.rglob("*") if item.is_dir())]
    for folder in directories:
        folder.chmod(0o555)
    tree_digest = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"]
    try:
        yield tree_digest(files)
    finally:
        for folder in directories:
            folder.chmod(0o755)


def _request(port, data, *, token=None, route="/v1/resident-witness"):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    request = Request(f"http://127.0.0.1:{port}{route}", data=canonical(data).encode(), headers=headers)
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=1) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


@contextmanager
def _running(tmp_path, package, *, opt_in):
    config, policy = setup(tmp_path)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        config["port"] = listener.getsockname()[1]
    config_path, policy_path = tmp_path / "bridge.json", tmp_path / "policy.json"
    feishu = tmp_path / "feishu.env"
    feishu.write_text("FEISHU_APP_ID=cli-mac\nFEISHU_APP_SECRET=local-fixture\n")
    feishu.chmod(0o600)
    roster = {name: {k: v for k, v in role.items() if k != "token"} for name, role in config["nodes"].items()}
    policy.update(feishu_env=str(feishu), field_admission_v1=dict(
        field_plan_sha256=_pin(b"fixture plan"), roster_sha256=digest(["mac", roster]),
        sender_deployment_sha256=_pin(b"fixture sender"), budget=1000000, reserve=10000,
        windows={label: dict(mission=f"field-window-{label}", goal_sha256=_pin(b"same goal"),
                             template_sha256=_pin(label.encode()), approval_scope_sha256=_pin(("go" + label).encode()))
                 for label in ("A", "B")},
    ))
    if opt_in:
        policy["resident_witness_v1"] = True
    config_sha = _write_private(config_path, config)
    _write_private(policy_path, policy)
    with subprocess.Popen(
        [sys.executable, "-B", str(package / "private_feishu_service.py"), "--config", str(config_path),
         "--private-config", str(policy_path), "serve"],
        cwd=tmp_path,
        env={k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONPYCACHEPREFIX"}},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        try:
            deadline = monotonic() + 12
            while monotonic() < deadline:
                if process.poll() is not None:
                    raise AssertionError(f"fixture service exited: {process.communicate()}")
                try:
                    status, _ = _request(
                        config["port"], {}, token=config["nodes"]["mac"]["token"], route="/v1/outbox",
                    )
                    assert status == 200
                    break
                except URLError:
                    Event().wait(0.05)
            else:
                raise AssertionError("fixture service did not listen on loopback")
            yield process, config, policy, config_sha
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


def _signed_request(role, token):
    return dict(role=role, challenge=CHALLENGE, proof=_proof(token, REQUEST_DOMAIN, [role, CHALLENGE]))


@pytest.mark.platforms("macos", "linux")
def test_witness_authenticates_both_roles_and_proves_resident_disk_and_listener(tmp_path):
    package = tmp_path / "package"
    with _frozen_package(package) as release, _running(tmp_path, package, opt_in=True) as inputs:
        process, config, policy, config_sha = inputs
        port = config["port"]
        database = Path(config["database"])
        identity = database.stat()
        database_pin = _pin(database.read_bytes())
        mac = config["nodes"]["mac"]["token"]
        ubuntu = config["nodes"]["ubuntu"]["token"]
        assert _request(port, _signed_request("ubuntu", mac))[0] == 403
        assert _request(port, {}, token=mac)[0] in {400, 403}
        good = {}
        for role, token in (("mac", mac), ("ubuntu", ubuntu)):
            before = datetime.now(UTC)
            status, payload = _request(port, _signed_request(role, token))
            assert status == 200, payload
            proof = payload.pop("proof")
            assert proof == _proof(token, RESPONSE_DOMAIN, payload)
            assert before <= datetime.fromisoformat(payload.pop("checked_at_utc")) <= datetime.now(UTC)
            assert payload.pop("role") == role
            assert payload.pop("challenge") == CHALLENGE
            assert mac not in canonical(payload) and ubuntu not in canonical(payload)
            assert payload.pop("boot_id").strip()
            assert payload == {
                "pid": process.pid, "listener_pid": process.pid,
                "started_at_utc": datetime.fromtimestamp(psutil.Process(process.pid).create_time(), UTC).isoformat(),
                "listener_port": port, "package": str(package), "release": release, "database": str(database),
                "database_device": identity.st_dev, "database_inode": identity.st_ino,
                "policy_sha256": digest(policy), "controller_roster_sha256": config_sha,
                "default_template_sha256": _pin(Path(policy["template"]).read_bytes()),
            }
            good[role] = payload
        assert good["mac"] == good["ubuntu"]
        assert _pin(database.read_bytes()) == database_pin

        # A byte-identical replacement must not attest to the inode previously loaded.
        replacement = database.with_suffix(".replacement")
        replacement.write_bytes(database.read_bytes())
        replacement.chmod(0o600)
        replacement.replace(database)
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
            assert db.execute("SELECT count(*) FROM feishu_binding").fetchone() == (1,)
        assert _request(port, _signed_request("mac", mac))[0] == 409


@pytest.mark.platforms("macos", "linux")
def test_witness_is_absent_without_explicit_enablement(tmp_path):
    package = tmp_path / "package"
    with _frozen_package(package), _running(tmp_path, package, opt_in=False) as inputs:
        _, config, _, _ = inputs
        token = config["nodes"]["mac"]["token"]
        assert _request(config["port"], _signed_request("mac", token), token=token)[0] == 404
