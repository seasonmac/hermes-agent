"""A native zero-output summary has a technical result, without a second turn."""

import json
from pathlib import Path
import sqlite3
import sys

import pytest

import private_mission
import private_group_selector
import private_selector_preflight
from collab_runtime.store import digest
from private_feishu_observation import export
from private_feishu_service import PrivateBridge, run_private
from private_group_rounds import verified_rounds
from private_html_smoke import CHROME
from private_mission_portfolio import audit
from private_mission_transport import NativeTurnFailed, identity
from test_private_feishu_service import event, human_envelope, setup
from test_private_group_evidence_preflight import StackQuestionStation
from test_private_group_quote_summary import ReviewingStation
from test_private_group_source_supplement import setup_routes
from test_private_mission_lineage import ParentGateway


FLAG = "group_empty_summary_settlement_v1"


def empty_response(
    packet, config, *, replay, visible=0, body_sent="2026-11-23T03:29:58Z"
):
    native = "native-" + packet["attempt"]
    return json.dumps(
        dict(
            identity(packet),
            hostname=config["hostname"],
            source_sha256=config["sha256"],
            fingerprint=digest([packet, "closed"]),
            receipt_replay=replay,
            status="failed",
            error="RuntimeError",
            detail="native turn unspecified",
            native_id=native,
            native_id_kind="turn",
            native_entry="AIAgent.run_conversation",
            native_completed=False,
            native_exit_reason="unspecified",
            mode="closed",
            max_reads=0,
            captures=[],
            usage=None,
            final_response=None,
            finished_at="2026-11-23T03:30:00Z",
            turns=[
                dict(
                    turn_id=native,
                    native_completed=False,
                    native_exit_reason="unspecified",
                    response=None,
                )
            ],
            provider_requests=[
                dict(
                    round=1,
                    http_status=200,
                    finish_reason="stop",
                    provider_response_id="wire-test",
                    body_sent=body_sent,
                    visible_bytes=visible,
                    visible_sha256=None,
                    tool_calls=False,
                )
            ],
        )
    ).encode()


class EmptySummaryWorker(ParentGateway):
    def __init__(self, name, *, summary):
        super().__init__(name, [{"owner": "ubuntu", "objective": "Check first"}])
        self.summary = summary
        self.summary_calls = []

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        if "children" not in packet["payload"]:
            receipt = json.loads(super().invoke(argv, **kwargs))
            receipt["provider_requests"] = []
            receipt["usage"] = None
            return json.dumps(receipt).encode()
        self.summary_calls.append("--query-only" in argv)
        if self.summary == "transport_missing":
            raise OSError("no original terminal receipt returned")
        if self.summary == "valid":
            return super().invoke(argv, **kwargs)
        return empty_response(
            packet,
            self.config,
            replay="--query-only" in argv,
            visible=int(self.summary == "contradictory"),
            body_sent=None
            if self.summary == "missing_wire"
            else "2026-11-23T03:29:58Z",
        )


def group_config(monkeypatch, *, summary, enable=True):
    routes = {
        name: EmptySummaryWorker(name, summary=summary) for name in ("mac", "ubuntu")
    }
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    cfg = dict(
        lead="mac",
        slots=3,
        nodes={n: r.config for n, r in routes.items()},
        group_ledger_summary_v1=True,
    )
    if enable:
        cfg[FLAG] = True
    return cfg, routes


@pytest.mark.parametrize("extra_rounds", [False, True])
def test_technical_reply_uses_original_feishu_post_and_ledger_on_cold_replay(
    tmp_path, monkeypatch, extra_rounds
):
    config, policy = setup(tmp_path)
    template, routes = group_config(monkeypatch, summary="empty")
    if extra_rounds:
        template["group_opportunity_rounds_v1"] = {"additional_rounds": 2}
    Path(policy["template"]).write_text(json.dumps(template), encoding="utf-8")
    bridge = PrivateBridge(config, policy)
    mid, goal = "private-empty-summary", "Check the observed use independently"
    callback = event(f"[Mission {mid}] {goal}")
    assert bridge.inbound("mac", callback)["action"] == "private_queued"

    sent = []

    def reply(post):
        sent.append(post)
        if len(sent) == 1:
            raise TimeoutError("simulated reply ACK loss")
        return "om_technical"

    with pytest.raises(TimeoutError):
        bridge.process(mid, run_private, reply)
    reopened = PrivateBridge(config, policy)
    reopened.process(
        mid, lambda *_: pytest.fail("redispatched after reply ACK loss"), reply
    )
    assert len(sent) == 2 and sent[0] == sent[1]
    assert sent[0]["trigger"] == callback["message_id"]
    assert "主理人总结回合未返回可见内容" in sent[0]["text"]
    assert "研发启动 0 次" in sent[0]["text"]
    root = Path(policy["state_root"]) / mid
    frozen = json.loads((root / "contract.json").read_bytes())
    assert not (root / "opportunity-round-1").exists()
    assert routes["mac"].summary_calls == [False]

    original = "turn:" + digest([mid, "summary"])
    with sqlite3.connect(root / "mission.sqlite") as db:
        assert db.execute(
            "SELECT state,native_id FROM attempts WHERE id=?", (original,)
        ).fetchone() == (
            "failed",
            "native-" + original,
        )
        assert db.execute(
            "SELECT COUNT(*) FROM private_parent_summaries"
        ).fetchone() == (0,)
    parent = audit(root)
    assert parent["summary"] is None and parent["summary_turn"] is None
    assert (
        parent["children"][0]["archive_reason"] == "No support for a bounded proposal"
    )
    assert parent["summary_failure"]["attempt"] == original

    for route in routes.values():
        monkeypatch.setattr(
            route, "invoke", lambda *a, **kw: pytest.fail("duplicate submit or query")
        )
    result = run_private(root, frozen)
    assert sent[0]["text"] == result["body"]
    assert result["summary_failure"] == parent["summary_failure"]
    if extra_rounds:
        verified_rounds(root, frozen, result)
    assert reopened.inbound("mac", callback)["action"] == "ignore"
    reopened.process(
        mid,
        lambda *_: pytest.fail("redispatched"),
        lambda *_: pytest.fail("duplicate reply"),
    )

    gateway = tmp_path / "gateway.sqlite"
    with sqlite3.connect(gateway) as db:
        db.execute("CREATE TABLE observed(trigger, packet, nonce, ready, envelope)")
        db.execute(
            "INSERT INTO observed VALUES(?,?,?,?,?)",
            (
                callback["message_id"],
                json.dumps(callback),
                callback["delivery_nonce"],
                1,
                json.dumps(human_envelope(callback)),
            ),
        )
    exported = export(config, policy, gateway, mid)
    assert exported["final_group_reply_count"] == 1
    assert exported["cold_replay"]["same_sql_dump"]
    assert exported["cold_replay"]["new_native_or_provider_requests"] == 0
    assert exported["verified_group_result"] == result["body"]
    assert exported["summary_failure"] == {
        key: value
        for key, value in result["summary_failure"].items()
        if key not in ("native_id", "native_session_id")
    }
    with sqlite3.connect(config["database"]) as db:
        (native,) = db.execute(
            "SELECT details FROM journal WHERE event='feishu_native_result'"
        ).fetchone()
        assert json.loads(native)["action"] == "failed"
        db.execute("UPDATE journal SET details='{}' WHERE event='feishu_native_result'")
    with pytest.raises(ValueError, match="shared failure"):
        export(config, policy, gateway, mid)
    with sqlite3.connect(config["database"]) as db:
        db.execute(
            "UPDATE journal SET details=? WHERE event='feishu_native_result'", (native,)
        )
        if not extra_rounds:
            db.execute(
                "UPDATE private_group_jobs SET completion=?",
                (json.dumps(dict(result, body="fabricated summary")),),
            )
    if not extra_rounds:
        with pytest.raises(ValueError, match="summary failure settlement"):
            export(config, policy, gateway, mid)

    receipt_path = root / "receipts" / (digest(original) + ".json")
    tampered = json.loads(receipt_path.read_bytes())
    tampered["provider_requests"][0]["visible_bytes"] = 1
    receipt_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="summary"):
        run_private(root, frozen)


@pytest.mark.parametrize(
    ("summary", "enable"),
    [("contradictory", True), ("missing_wire", True), ("empty", False)],
)
def test_unproved_or_legacy_summary_remains_unknown(
    tmp_path, monkeypatch, summary, enable
):
    cfg, routes = group_config(monkeypatch, summary=summary, enable=enable)
    cfg.update(mission="legacy", goal="Check independent evidence")
    with pytest.raises(NativeTurnFailed):
        run_private(tmp_path, cfg)
    original = "turn:" + digest(["legacy", "summary"])
    with sqlite3.connect(tmp_path / "mission.sqlite") as db:
        assert db.execute(
            "SELECT state,native_id FROM attempts WHERE id=?", (original,)
        ).fetchone() == (
            "unknown",
            None,
        )
    assert not audit(tmp_path)
    assert routes["mac"].summary_calls == [False]


def test_opt_in_preserves_valid_native_summary(tmp_path, monkeypatch):
    cfg, routes = group_config(monkeypatch, summary="valid")
    cfg.update(mission="ordinary", goal="Check independent evidence")
    result = run_private(tmp_path, cfg)
    assert "summary_failure" not in result
    assert audit(tmp_path)["summary_turn"] == result["native_turn_id"]
    assert routes["mac"].summary_calls == [False]


def test_exact_original_query_can_settle_without_resubmitting_summary(
    tmp_path, monkeypatch
):
    cfg, routes = group_config(monkeypatch, summary="transport_missing")
    cfg.update(mission="query-existing", goal="Check independent evidence")
    with pytest.raises(OSError):
        run_private(tmp_path, cfg)
    routes["mac"].summary = "empty"
    result = run_private(tmp_path, cfg)
    assert result["summary_failure"]["reason"] == "native_summary_unavailable"
    assert routes["mac"].summary_calls == [False, True]
    for route in routes.values():
        monkeypatch.setattr(
            route, "invoke", lambda *a, **kw: pytest.fail("already settled original")
        )
    assert run_private(tmp_path, cfg) == result


def test_query_never_overwrites_a_different_original_terminal_receipt(
    tmp_path, monkeypatch
):
    cfg, routes = group_config(monkeypatch, summary="contradictory")
    cfg.update(mission="contradictory-terminal", goal="Check independent evidence")
    with pytest.raises(NativeTurnFailed):
        run_private(tmp_path, cfg)
    attempt = "turn:" + digest([cfg["mission"], "summary"])
    path = tmp_path / "receipts" / (digest(attempt) + ".json")
    before = path.read_bytes()
    routes["mac"].summary = "empty"
    with pytest.raises(ValueError, match="terminal receipt changed"):
        run_private(tmp_path, cfg)
    assert path.read_bytes() == before
    assert routes["mac"].summary_calls == [False, True]
    assert audit(tmp_path) is None


@pytest.mark.parametrize(
    "change",
    ["binding", "native_turn", "double_pin", "double_terminal", "child_return"],
)
def test_cold_audit_requires_original_binding_turn_and_unique_journal(
    tmp_path, monkeypatch, change
):
    cfg, routes = group_config(monkeypatch, summary="empty")
    cfg.update(mission="wrong-frozen-fact", goal="Check independent evidence")
    result = run_private(tmp_path, cfg)
    attempt = result["summary_failure"]["attempt"]
    if change == "native_turn":
        path = tmp_path / "receipts" / (digest(attempt) + ".json")
        receipt = json.loads(path.read_bytes())
        receipt["turns"][0]["turn_id"] = "unrelated"
        path.write_text(json.dumps(receipt), encoding="utf-8")
    else:
        with sqlite3.connect(tmp_path / "mission.sqlite") as db:
            if change == "binding":
                db.execute(
                    "UPDATE bindings SET native_target='elsewhere' WHERE id=(SELECT binding FROM attempts WHERE id=?)",
                    (attempt,),
                )
            elif change == "child_return":
                db.execute(
                    "UPDATE private_child_assignments SET result=NULL WHERE parent=?",
                    (cfg["mission"],),
                )
            else:
                kind = (
                    "empty_parent_summary_receipt"
                    if change == "double_pin"
                    else "terminal"
                )
                db.execute(
                    """INSERT INTO journal (mission,event,subject,details)
                              SELECT mission,event,subject,details FROM journal WHERE subject=? AND event=?""",
                    (attempt, kind),
                )
    with pytest.raises(ValueError, match="summary"):
        audit(tmp_path)
    for route in routes.values():
        monkeypatch.setattr(
            route,
            "invoke",
            lambda *a, **kw: pytest.fail(
                "technical summary replay reentered native work"
            ),
        )
    with pytest.raises(ValueError, match="summary"):
        run_private(tmp_path, cfg)


@pytest.mark.skipif(
    not Path(CHROME).is_file(),
    reason="local Chrome required for the approved private build",
)
def test_technical_summary_reports_existing_verified_private_package(
    tmp_path, monkeypatch
):
    _, config = setup_routes(monkeypatch, "index")

    class AcceptedStation(ReviewingStation):
        def invoke(self, argv, **kwargs):
            if "-c" not in argv:
                packet = json.loads(kwargs["input"])
                if "children" in packet["payload"]:
                    return empty_response(
                        packet, self.config, replay="--query-only" in argv
                    )
            return super().invoke(argv, **kwargs)

    stations = {
        name: AcceptedStation(name, StackQuestionStation.quote)
        for name in ("mac", "ubuntu")
    }
    monkeypatch.setattr(private_mission, "Route", lambda cfg: stations[cfg["hostname"]])
    config.update(
        group_evidence_handoff_v1=True,
        group_primary_evidence_identity_v1=True,
        group_stack_question_identity_v1=True,
        group_review_quote_repair_v1=True,
        group_ledger_summary_v1=True,
        browser_python=sys.executable,
        public_request_channels=[dict(url=StackQuestionStation.index)],
        **{FLAG: True},
    )
    result = run_private(tmp_path, config)
    audited = audit(tmp_path)
    assert audited["summary_turn"] is None
    assert audited["children"][0]["release_pass"]
    assert "研发启动 1 次，已打包 1 个，私有预检通过 1 个" in result["body"]
    for station in stations.values():
        monkeypatch.setattr(
            station, "invoke", lambda *a, **kw: pytest.fail("duplicate native turn")
        )
        monkeypatch.setattr(
            station, "capture", lambda *a, **kw: pytest.fail("duplicate GET")
        )
    assert run_private(tmp_path, config) == result


def test_technical_summary_selector_projection_never_dispatches_unstarted_check(
    tmp_path, monkeypatch
):
    cfg, _ = group_config(monkeypatch, summary="empty")
    cfg.update(mission="summary-with-selector", goal="Check independent evidence")
    result = run_private(tmp_path, cfg)
    selector_config = dict(
        cfg, private_acceptance_coverage_v1=True, group_selector_preflight_v2=True
    )
    candidate = (cfg["mission"] + ".1", "a" * 64)
    monkeypatch.setattr(private_group_selector, "candidates", lambda *_: [candidate])
    monkeypatch.setattr(private_selector_preflight, "inspect_source", lambda *_: {})
    monkeypatch.setattr(
        private_selector_preflight,
        "run_stage",
        lambda *_a, **_kw: pytest.fail("started native selector"),
    )
    assert (
        private_group_selector.attach(
            tmp_path, selector_config, result, technical_exit=True
        )
        == result
    )
    assert (
        private_group_selector.audit(tmp_path, selector_config, allow_unstarted=True)
        == []
    )
    assert not private_group_selector.stage_path(tmp_path, *candidate).exists()
