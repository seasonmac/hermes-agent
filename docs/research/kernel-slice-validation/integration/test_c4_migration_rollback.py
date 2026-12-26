"""Exercise prior controller behavior and C3a/C4 facts across a v6 cutover."""

from contextlib import closing
import json
from pathlib import Path
from shutil import copy2, copytree
import sqlite3
import subprocess
import sys

import pytest


RELEASE = "2c2a12b4a15cedf73f7160b967db0195d5f71b91d8e98da9356a23af37c11197"
HERE = Path(__file__).resolve().parent
REBUILD = HERE.parent / "reproducibility"
RUNTIME = HERE.parents[4] / "collaboration-runtime" / "src" / "collab_runtime"
CORE = ("store.py", "nodes.py", "native.py", "runner.py", "kernel.py")


@pytest.fixture(scope="module")
def packages(tmp_path_factory):
    root = tmp_path_factory.mktemp("rollback-packages")
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            REBUILD / "rebuild.py",
            "build",
            "--source",
            REBUILD / "releases" / "2c2a12b4",
            "--release",
            RELEASE,
            "--output",
            root,
        ],
        check=True,
        timeout=15,
        capture_output=True,
    )
    sealed = root / RELEASE
    variants = {"legacy": sealed}
    for name, members in (("store_only", ("store.py",)), ("core", CORE)):
        target = root / name
        copytree(sealed, target)
        for member in members:
            copy2(RUNTIME / member, target / "collab_runtime" / member)
        variants[name] = target
    return variants


def _probe(name, package, scratch):
    subprocess.run(
        [sys.executable, "-I", "-B", __file__, name, package, scratch],
        check=True,
        timeout=15,
    )


@pytest.fixture
def cutover(packages, tmp_path):
    _probe("before_cutover", packages["legacy"], tmp_path)
    _probe("after_cutover", packages["core"], tmp_path)
    return tmp_path


@pytest.mark.parametrize("variant", ["legacy", "store_only", "core"])
def test_prior_controller_rollback_retains_native_authority_and_post_cutover_facts(
    variant,
    packages,
    cutover,
):
    _probe(variant, packages[variant], cutover)


def _read_shared(scratch):
    return sqlite3.connect((scratch / "shared.sqlite").as_uri() + "?mode=ro", uri=True)


def _raw_snapshot(scratch):
    with closing(_read_shared(scratch)) as db:
        return list(db.iterdump())


def _version(scratch):
    with closing(_read_shared(scratch)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def _before_cutover(scratch):
    from collab_runtime.feishu_bridge import Bridge
    from test_c4_field_boundary import _config, _event, _result

    bridge = Bridge(_config(scratch))
    admitted = bridge.inbound("lead", _event("ordinary"))
    assert admitted["action"] == "turn"
    (scratch / "callback.json").write_text(json.dumps(_result(admitted["attempt_id"])))
    assert _version(scratch) == 5


def _after_cutover(scratch):
    from collab_runtime.feishu_bridge import Bridge
    from test_c4_field_boundary import _config

    bridge = Bridge(_config(scratch))
    assert _version(scratch) == 6
    packet = json.loads((scratch / "callback.json").read_bytes())
    receipt = bridge.result("lead", packet)
    assert receipt["projection"] is not None
    (scratch / "post-cutover-receipt.json").write_text(json.dumps(receipt))

    kernel = bridge.kernel
    kernel.bootstrap("recovery", "recovery-scope", ("lead", "peer"), 20)
    kernel.add_step("recovery", "work", "lead")
    kernel.bind("recovery", "bound", "lead", "hermes", "lead-node")
    kernel.attach_native_binding(
        "recovery",
        "bound",
        authority="test-authority",
        native_target="original-session",
        submission_principal="original-principal",
    )
    kernel.admit(
        "recovery",
        "work",
        "lost-id",
        "bound",
        {"text": "Original admitted input"},
        reserve=8,
    )
    assert kernel.claim("lost-id") is not None
    kernel.unknown("lost-id")
    assert kernel.status("recovery")["reserved"] == 8
    _record_source_hold(kernel)


def _record_source_hold(kernel):
    from hashlib import sha256
    from source_revalidation import SourceRevalidation

    mission = "freshness"
    kernel.bootstrap(mission, "freshness-scope", ("lead", "peer"), 20)
    kernel.add_step(mission, "source", "lead")
    kernel.add_step(mission, "consumer", "peer")
    kernel.add_dependency(mission, "consumer", "source")
    kernel.bind(mission, "source-worker", "lead", "hermes", "source-node")
    kernel.bind(mission, "consumer-worker", "peer", "hermes", "consumer-node")
    kernel.admit(mission, "source", "accepted-source", "source-worker", {}, reserve=1)
    assert kernel.claim("accepted-source") is not None
    kernel.accept("accepted-source", "native-source")
    kernel.finish(
        "accepted-source", "native-source", "completed", result={"source": "accepted"}
    )
    kernel.verify(mission, "source", "operator")
    observer = SourceRevalidation(
        kernel, observation_grants={(mission, "catalog", "observer")}
    )
    observer.bind(
        mission,
        "catalog",
        principal="observer",
        content_sha256=sha256(b"v1").hexdigest(),
        accepted_attempt="accepted-source",
    )
    observer.observe(
        mission,
        "catalog",
        "changed",
        principal="observer",
        expected_version=1,
        content_sha256=sha256(b"v2").hexdigest(),
    )


def _legacy(scratch):
    from collab_runtime.feishu_bridge import Bridge
    from collab_runtime.store import Rejected
    from test_c4_field_boundary import _config

    original = _raw_snapshot(scratch)
    with pytest.raises(Rejected, match="unsupported_database_version"):
        Bridge(_config(scratch))
    assert _version(scratch) == 6
    assert _raw_snapshot(scratch) == original


def _read_prior_behavior(scratch):
    from collab_runtime.feishu_bridge import Bridge
    from test_c4_field_boundary import _config

    original = _raw_snapshot(scratch)
    bridge = Bridge(_config(scratch))
    packet = json.loads((scratch / "callback.json").read_bytes())
    receipt = json.loads((scratch / "post-cutover-receipt.json").read_bytes())
    assert bridge.result("lead", packet) == receipt
    (message,) = bridge.kernel.messages("ordinary")
    assert message["message"]["body"] == packet["body"]
    assert _raw_snapshot(scratch) == original
    return bridge


def _store_only(scratch):
    from collab_runtime.runner import NativeRoutes, reconcile

    bridge = _read_prior_behavior(scratch)

    calls = []

    def legacy_view(method, params):
        calls.append((method, params))
        # The accepted original request is already terminal and has left pending.
        assert method == "session.resume"
        return {"session_id": "original-session", "pending": []}

    original = _raw_snapshot(scratch)
    routes = NativeRoutes({("hermes", "lead-node", "test-authority"): legacy_view})
    assert reconcile(bridge.kernel, "recovery", routes) == {"lost-id": "unknown"}
    assert calls == [("session.resume", {"session_id": "original-session"})]
    assert bridge.kernel.status("recovery")["reserved"] == 8
    assert bridge.kernel.attempt("lost-id").native_id is None
    assert _raw_snapshot(scratch) == original


def _advance_prior_group(bridge, scratch):
    receipt = json.loads((scratch / "post-cutover-receipt.json").read_bytes())
    projection = receipt["projection"]
    bridge.project(
        "lead",
        {
            "projection_id": projection["projection_id"],
            "chat_id": "chat-lead",
            "message_id": "local-peer-callback",
        },
    )
    packet = {
        "directed_output_safe": True,
        "receiving_app_id": "app-peer",
        "chat_id": "chat-peer",
        "sender_id": "app-lead",
        "sender_type": "app",
        "mentions": ["open-peer"],
        "message_id": "local-peer-callback",
        "delivery_nonce": "local-peer-callback",
        "text": projection["text"],
    }
    continued = bridge.inbound("peer", packet)
    assert continued["kind"] == "peer" and continued["body"] == "Count sealed boxes."
    assert bridge.inbound("peer", packet) == continued
    replied = bridge.result(
        "peer",
        {
            "chat_id": "chat-peer",
            "kind": "reply",
            "body": "Counted three.",
            "native_session_id": "peer-session",
            "native_turn_id": "peer-turn",
            "attempt_id": continued["attempt_id"],
            "trigger_message_id": "local-peer-callback",
            "request_id": continued["request_id"],
            "response_status": "answered",
        },
    )
    assert replied["projection"]["text"].endswith("Counted three.")
    assert len(bridge.kernel.status("ordinary")["attempts"]) == 2
    assert len(bridge.kernel.messages("ordinary")) == 2


def _core(scratch):
    from collab_runtime.runner import NativeRoutes, reconcile
    from collab_runtime.store import Rejected

    bridge = _read_prior_behavior(scratch)
    _advance_prior_group(bridge, scratch)
    kernel = bridge.kernel
    bound = kernel.native_binding("recovery", "bound")
    assert bound.submission_principal == "original-principal"
    attempt = kernel.attempt("lost-id")
    calls = []

    def lookup(method, params):
        assert method == "prompt.lookup_receipt"
        assert params == {
            "session_id": "original-session",
            "request_id": "lost-id",
            "principal_id": "original-principal",
            "input_digest": attempt.payload_hash,
            "include_result": True,
        }
        calls.append(method)
        return {
            "receipt": {
                "ref": {"session_id": "original-session"},
                "admission_id": "original-admission",
                "status": "terminal",
                "outcome": "completed",
                "result": {"checked": True},
                "usage": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
            }
        }

    routes = NativeRoutes(
        {("hermes", "lead-node", "test-authority"): lookup},
        hermes_terminal_token_usage=True,
    )
    assert reconcile(kernel, "recovery", routes) == {"lost-id": "completed"}
    assert reconcile(kernel, "recovery", routes) == {}
    assert calls == ["prompt.lookup_receipt"]
    assert kernel.attempt("lost-id").native_id == "original-admission"
    assert kernel.attempt("lost-id").payload_hash == attempt.payload_hash
    assert kernel.status("recovery")["used"] == 3
    assert kernel.status("recovery")["reserved"] == 5
    assert not kernel.messages("recovery")
    assert kernel.step_state("freshness", "source") == "verified"
    with pytest.raises(Rejected, match="step_not_ready"):
        kernel.admit("freshness", "consumer", "retry", "consumer-worker", {}, reserve=1)
    with kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT version FROM source_freshness").fetchone()[0] == 2
        assert (
            db.execute("SELECT count(*) FROM source_revalidation_holds").fetchone()[0]
            == 2
        )
    assert _version(scratch) == 6


if __name__ == "__main__":
    scenario, package, scratch = sys.argv[1:]
    sys.path[:0] = [package, str(HERE)]
    {
        "before_cutover": _before_cutover,
        "after_cutover": _after_cutover,
        "legacy": _legacy,
        "store_only": _store_only,
        "core": _core,
    }[scenario](Path(scratch))
