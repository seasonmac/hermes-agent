"""Exercise constructor compatibility with isolated v5 and v6 controller builds."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest


_LEGACY = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"


@pytest.fixture(scope="module")
def releases(tmp_path_factory):
    root = Path(__file__).resolve().parents[2]
    scratch = tmp_path_factory.mktemp("staged-controller-builds")
    kit = root / "reproducibility"
    runpy.run_path(str(kit / "rebuild.py"))["build"](SimpleNamespace(
        source=kit / "releases" / _LEGACY[:8], output=scratch, release=_LEGACY,
    ))
    base = scratch / _LEGACY
    current_runtime = Path(__file__).resolve().parents[6] / "collaboration-runtime/src/collab_runtime"
    builds = {"base": base, "v5": scratch / "resident-v5", "v6": scratch / "resident-v6"}
    for key, runtime in (("v5", base / "collab_runtime"), ("v6", current_runtime)):
        package = builds[key]
        shutil.copytree(base, package, ignore=shutil.ignore_patterns("collab_runtime"))
        for path in (root / "integration").glob("private_*.py"):
            shutil.copy2(path, package)
        shutil.copytree(runtime, package / "collab_runtime", ignore=shutil.ignore_patterns("__pycache__"))
    return builds


def _field_policy():
    return {"field_admission_v1": {
        "windows": {label: dict(mission=f"field-{label}", goal_sha256="a" * 64,
                               template_sha256="b" * 64, approval_scope_sha256=pin * 64)
                    for label, pin in (("A", "c"), ("B", "d"))},
        "budget": 1000, "reserve": 50, "field_plan_sha256": "e" * 64,
        "roster_sha256": "f" * 64, "sender_deployment_sha256": "0" * 64,
    }}


def _open_test_ledger(package, config, policy, tmp_path):
    policy = dict(policy, state_root=str(tmp_path / "fixture-state"))
    output = subprocess.run([
        sys.executable, "-I", "-B", "-c",
        "import json,sys; sys.path.insert(0,sys.argv[1]); "
        "from private_feishu_service import PrivateBridge; PrivateBridge(*json.load(sys.stdin))",
        str(package),
    ], input=json.dumps([config, policy]).encode(), cwd=tmp_path, capture_output=True, timeout=15, check=False)
    assert output.returncode == 0, output.stderr.decode()


@pytest.fixture
def original(releases, tmp_path, monkeypatch):
    from test_field_legacy_cutover_guard import backup

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "integration"))
    from test_private_feishu_service import setup

    config, policy = setup(tmp_path)
    policy.update(_field_policy())

    def make(*, with_field=True):
        from field_cutover_history import LedgerSnapshot

        launch_policy = policy if with_field else {key: value for key, value in policy.items()
                                                  if key != "field_admission_v1"}
        _open_test_ledger(releases["v5" if with_field else "base"], config, launch_policy, tmp_path)
        db = Path(config["database"])
        identity = db.stat()
        with closing(sqlite3.connect(db)) as reader:
            assert reader.execute("PRAGMA user_version").fetchone() == (5,)
            assert bool(reader.execute("SELECT 1 FROM sqlite_schema WHERE name='private_field_admissions'").fetchone()) == with_field
        ref = backup(config, tmp_path / "original.sqlite")
        return LedgerSnapshot(ref, identity.st_dev, identity.st_ino, _LEGACY, time.time_ns())

    return config, policy, make


def test_staged_v5_opens_preinitialized_field_ledger_without_changes(releases, original):
    from field_cutover_preflight import verify_staged_constructor
    from field_legacy_cutover_guard import _state

    config, policy, make = original
    snapshot = make()
    ledger = Path(config["database"])
    initial = ledger.read_bytes()
    template_pin = sha256(Path(policy["template"]).read_bytes()).hexdigest()
    result = verify_staged_constructor(snapshot, target_package_root=releases["v5"], python=Path(sys.executable),
                                       config=config, policy=policy, template_sha256=template_pin)
    assert result == _state(snapshot.reference[0])
    assert ledger.read_bytes() == initial
    assert sha256(snapshot.reference[0].read_bytes()).hexdigest() == snapshot.reference[1]
    assert not Path(policy["state_root"]).exists()


@pytest.mark.parametrize("case", ["field-init", "v6-migration"])
def test_staged_constructor_rejects_schema_changes_before_live_access(releases, original, case):
    from field_cutover_preflight import verify_staged_constructor

    config, policy, make = original
    snapshot = make(with_field=case != "field-init")
    ledger = Path(config["database"])
    initial = ledger.read_bytes()
    with pytest.raises(ValueError, match="changed"):
        verify_staged_constructor(snapshot, target_package_root=releases["v5" if case == "field-init" else "v6"],
                                  python=Path(sys.executable), config=config, policy=policy)
    assert ledger.read_bytes() == initial
    assert not Path(policy["state_root"]).exists()


def test_staged_constructor_blocks_socket_even_if_candidate_suppresses_error(original, tmp_path):
    from field_cutover_preflight import verify_staged_constructor

    config, policy, make = original
    snapshot = make()
    package = tmp_path / "guard-probe"
    package.mkdir()
    (package / "private_feishu_service.py").write_text(
        "import socket\n"
        "class PrivateBridge:\n"
        "    def __init__(self, config, policy):\n"
        "        try:\n"
        "            socket.socket().close()\n"
        "        except RuntimeError:\n"
        "            pass\n"
    )
    with pytest.raises(ValueError, match="isolated"):
        verify_staged_constructor(snapshot, target_package_root=package, python=Path(sys.executable),
                                  config=config, policy=policy)
