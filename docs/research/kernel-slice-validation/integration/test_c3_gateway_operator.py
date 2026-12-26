"""Recovery boundaries of the ordinary Mission operator entry."""

from contextlib import asynccontextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest


@pytest.fixture
def operator(tmp_path, monkeypatch):
    runtime = Path(__file__).resolve().parents[5] / "collaboration-runtime" / "src"
    monkeypatch.syspath_prepend(str(runtime))
    from collab_runtime.kernel import Kernel
    from collab_runtime.store import canonical
    from gateway.owner_identity import host_owner_subject
    from hermes_state_local import POLICY_PREFIX
    from hermes_cli.gateway_client import DISCONNECTED, GatewayClientError, GatewayRPCError
    from hermes_cli.gateway_runtime import GatewayDiscovery, GatewayEndpoint
    from hermes_constants import get_hermes_home
    from tui_gateway import launch_profile_policy

    import c3_gateway_operator as entry

    profile = tmp_path / "profile"
    profile.mkdir(mode=0o700)
    profile = profile.resolve()
    principal = host_owner_subject()
    local_receipt = {
        "profile_id": str(profile), "principal_id": principal, "session_id": "session-1", "route": "local-route",
        "entry": {"session_id": "session-1", "origin": {"platform": "local", "chat_id": "session-1"}},
    }
    with sqlite3.connect(profile / "state.db") as db:
        db.execute("CREATE TABLE sessions(id, session_key, chat_id)")
        db.execute("INSERT INTO sessions VALUES ('session-1', 'local-route', 'session-1')")
        db.execute("CREATE TABLE state_meta(key, value)")
        db.execute("INSERT INTO state_meta VALUES (?, ?)", (POLICY_PREFIX + "session-1", json.dumps(local_receipt)))
    owner_state = {"pid": 9, "answering_pid": 9, "hermes_home": str(profile), "gateway_state": "running",
                   "platforms": {}}

    def private_control(home, raw):
        assert home == profile and json.loads(raw)["verb"] == "status"
        return json.dumps({"protocol": 1, "id": 1, "ok": True, "result": owner_state}).encode()

    monkeypatch.setattr(entry, "private_control_query", private_control, raising=False)
    payload = {"text": "Bound evidence with non-ASCII: 档案"}
    frozen_text = canonical({**payload, "messages": []})
    endpoint = GatewayEndpoint(str(profile), "owner-1", 1, 1, "http://127.0.0.1:9999", "none", frozenset())
    kernel = Kernel(tmp_path / "mission.sqlite")
    kernel.bootstrap("mission", "ordinary", ("owner", "peer"), 100)
    kernel.add_step("mission", "review", "owner")
    calls = []
    terminal = {
        "ref": {"profile_id": str(profile), "session_id": "session-1"},
        "admission_id": "original-admission",
        "status": "terminal",
        "outcome": "completed",
        "result": {"text": "real result"},
    }

    def prepare(*, actor=principal, authority=str(profile), node="operator-node"):
        kernel.bind("mission", "owner-slot", "owner", "hermes", node)
        kernel.attach_native_binding(
            "mission", "owner-slot", authority=authority, native_target="session-1",
            submission_principal=actor,
        )
        kernel.admit("mission", "review", "attempt-1", "owner-slot", payload, reserve=12)

    class Client:
        session = "session-1"
        landed = False
        refusal = None
        supported = True
        drop_reply = True
        after_describe = None

        async def rpc(self, method, **params):
            calls[-1].append((method, params))
            if method == self.refusal:
                raise GatewayRPCError("permission_denied", -32001)
            if method == "runtime.describe":
                if self.after_describe is not None:
                    self.after_describe()
                return {"profile_id": str(profile), "instance_id": "owner-1", "authority_epoch": 1,
                        "capabilities": ["prompt-receipt-lookup-v1"] if self.supported else []}
            if method == "session.resume":
                assert params == {"session_id": "session-1", "omit_messages": True}
                return {"session_id": self.session, "authority_epoch": 1, "subscription_id": "sub-1"}
            if method == "prompt.submit":
                assert params == {"session_id": "session-1", "input_id": "attempt-1",
                                  "text": frozen_text, "submission_principal": principal}
                assert not self.landed
                self.landed = True
                if self.drop_reply:
                    raise GatewayClientError(DISCONNECTED)
                return {**terminal, "status": "queued"}
            if method == "prompt.lookup_receipt":
                assert params == {"session_id": "session-1", "request_id": "attempt-1",
                                  "principal_id": principal, "input_digest": sha256(frozen_text.encode()).hexdigest(),
                                  "include_result": True}
                assert self.landed
                return {"receipt": terminal}
            pytest.fail(f"Unexpected method {method}")

    client = Client()

    @asynccontextmanager
    async def connect(*, endpoint):
        assert endpoint is not None and endpoint.profile_id == str(profile)
        assert get_hermes_home() == profile
        calls.append([])
        yield client

    def reject_secrets(*_):
        pytest.fail("Gateway receipt operations do not read profile secrets")

    monkeypatch.setattr(launch_profile_policy, "owner_secret_scope", reject_secrets)
    monkeypatch.setattr(launch_profile_policy, "launch_secret_scope", reject_secrets)
    monkeypatch.setattr(entry, "discover_gateway_endpoint", lambda _: GatewayDiscovery("ready", endpoint))
    monkeypatch.setattr(entry, "connect_gateway", connect)

    def operate(operation):
        return entry.run_operation(
            kernel, operation, attempt_id="attempt-1", profile_home=profile, node="operator-node",
        )

    return SimpleNamespace(kernel=kernel, client=client, calls=calls, prepare=prepare, operate=operate,
                           terminal=terminal, entry=entry, profile=profile, owner_state=owner_state)


def test_lost_reply_recovers_exact_original_without_opening_session_or_submitting_again(operator):
    operator.prepare()
    assert operator.operate("dispatch") == "unknown"
    assert operator.kernel.attempt("attempt-1").native_id is None
    assert operator.kernel.status("mission")["reserved"] == 12
    assert operator.operate("reconcile") == "completed"
    assert operator.kernel.attempt("attempt-1").native_id == "original-admission"
    assert operator.operate("dispatch") == "completed"
    assert [[method for method, _ in socket] for socket in operator.calls] == [
        ["runtime.describe", "session.resume", "prompt.submit"],
        ["runtime.describe", "prompt.lookup_receipt"],
    ]


@pytest.mark.parametrize("mismatch", ["principal", "authority", "node"])
def test_scope_mismatch_never_claims_or_submits(operator, mismatch):
    from collab_runtime.store import Rejected

    operator.prepare(**{{"principal": "actor", "authority": "authority", "node": "node"}[mismatch]: "foreign"})
    with pytest.raises(Rejected):
        operator.operate("dispatch")
    assert operator.kernel.attempt("attempt-1").state == "pending"
    assert operator.calls == []


def test_unsupported_owner_and_rpc_refusal_preserve_distinct_states(operator):
    from collab_runtime.store import Rejected

    operator.prepare()
    operator.client.supported = False
    with pytest.raises(Rejected, match="gateway_lookup_unsupported"):
        operator.operate("dispatch")
    assert operator.kernel.attempt("attempt-1").state == "pending"

    operator.client.supported = True
    operator.client.refusal = "prompt.submit"
    with pytest.raises(Rejected, match="gateway_rpc_refused:prompt.submit:-32001"):
        operator.operate("dispatch")
    assert operator.kernel.attempt("attempt-1").state == "unknown"
    assert operator.kernel.status("mission")["reserved"] == 12
    assert not operator.client.landed


def test_unavailable_reconnect_keeps_original_reservation(operator, monkeypatch):
    from hermes_cli.gateway_runtime import GatewayDiscovery

    operator.prepare()
    assert operator.operate("dispatch") == "unknown"
    monkeypatch.setattr(operator.entry, "discover_gateway_endpoint", lambda _: GatewayDiscovery("inaccessible"))
    assert operator.operate("reconcile") == "unknown"
    assert operator.kernel.attempt("attempt-1").native_id is None
    assert operator.kernel.status("mission")["reserved"] == 12
    assert sum(method == "prompt.submit" for socket in operator.calls for method, _ in socket) == 1


def test_foreign_recovery_ref_keeps_running_attempt_and_events_unchanged(operator):
    from collab_runtime.store import Rejected

    operator.prepare()
    operator.client.drop_reply = False
    assert operator.operate("dispatch") == "running"
    before = operator.kernel.events("mission")
    operator.terminal["ref"]["profile_id"] = "other-profile"
    with pytest.raises(Rejected, match="gateway_receipt_scope"):
        operator.operate("reconcile")
    assert operator.kernel.attempt("attempt-1").state == "running"
    assert operator.kernel.events("mission") == before


@pytest.mark.parametrize("source", ["messaging-lane", "alias", "mixed-owner", "multiplex-root"])
def test_unproven_local_route_is_rejected_before_attach_or_claim(operator, source):
    from collab_runtime.store import Rejected

    operator.prepare()
    if source == "mixed-owner":
        operator.owner_state["platforms"] = {"feishu": {"state": "connected"}}
    elif source == "multiplex-root":
        operator.owner_state["served_profiles"] = ["default", "peer"]
    else:
        with sqlite3.connect(operator.profile / "state.db") as db:
            column = "session_key" if source == "messaging-lane" else "chat_id"
            db.execute(f"UPDATE sessions SET {column} = 'different-route'")
    with pytest.raises(Rejected, match="gateway_local_scope"):
        operator.operate("dispatch")
    assert operator.kernel.attempt("attempt-1").state == "pending"
    assert all(method == "runtime.describe" for socket in operator.calls for method, _ in socket)


def test_pause_between_preflight_and_claim_prevents_native_session_open(operator):
    operator.prepare()
    operator.client.after_describe = lambda: operator.kernel.control("mission", "pause", 1)
    assert operator.operate("dispatch") == "cancelled"
    assert [[method for method, _ in socket] for socket in operator.calls] == [["runtime.describe"]]


def test_owner_retarget_during_open_prevents_submit_and_holds_original(operator):
    from collab_runtime.store import Rejected

    operator.prepare()
    operator.client.session = "redirected-session"
    with pytest.raises(Rejected, match="gateway_session_mismatch"):
        operator.operate("dispatch")
    assert operator.kernel.attempt("attempt-1").state == "unknown"
    assert operator.kernel.status("mission")["reserved"] == 12
    assert [method for method, _ in operator.calls[-1]] == ["runtime.describe", "session.resume"]


def test_known_admission_also_reads_original_scope_without_cold_restore(operator):
    operator.prepare()
    operator.client.drop_reply = False
    assert operator.operate("dispatch") == "running"
    assert operator.kernel.attempt("attempt-1").native_id == "original-admission"
    assert operator.operate("reconcile") == "completed"
    assert [method for method, _ in operator.calls[-1]] == ["runtime.describe", "prompt.lookup_receipt"]


def test_cli_reads_existing_v6_ledger_and_discloses_only_outcome(operator, tmp_path, capsys):
    operator.prepare()
    args = ["--profile-home", str(operator.profile), "--node", "operator-node", "reconcile", "attempt-1"]
    absent = tmp_path / "uncreated.sqlite"
    with pytest.raises(SystemExit) as failure:
        operator.entry.main(["--database", str(absent), *args])
    assert failure.value.code == 2 and not absent.exists()
    capsys.readouterr()

    operator.entry.main(["--database", str(operator.kernel.store.path), *args])
    assert capsys.readouterr().out == '{"outcome": "pending"}\n'
    assert not operator.calls
