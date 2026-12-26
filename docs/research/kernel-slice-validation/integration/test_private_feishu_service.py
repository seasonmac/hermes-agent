import json
from pathlib import Path

import pytest
from collab_runtime.store import Rejected

from private_feishu_service import PrivateBridge


def node(name, other):
    return dict(
        app_id="cli-" + name,
        chat_id="oc-" + name,
        token=name * 40,
        self_ids=["ou-" + name],
        peer_sender_ids=["cli-" + other],
        peer_mention_id="ou-" + other,
        operator_ids=["human"],
    )


def setup(tmp_path):
    template = tmp_path / "template.json"
    template.write_text(json.dumps(dict(lead="mac", slots=8)))
    template.chmod(0o600)
    return (
        dict(
            database=str(tmp_path / "controller.sqlite"),
            lead="mac",
            nodes={"mac": node("mac", "ubuntu"), "ubuntu": node("ubuntu", "mac")},
        ),
        dict(
            template=str(template),
            mission_prefix="private-",
            state_root=str(tmp_path / "state"),
        ),
    )


def event(text, **kwargs):
    return dict(
        dict(
            directed_output_safe=True,
            receiving_app_id="cli-mac",
            chat_id="oc-mac",
            sender_id="human",
            sender_type="user",
            mentions=["ou-mac"],
            message_id="om_seed",
            delivery_nonce="0123456789abcdef",
            text=text,
        ),
        **kwargs,
    )


def human_envelope(packet):
    return {
        "header": {"event_type": "im.message.receive_v1", "app_id": packet["receiving_app_id"]},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": packet["sender_id"]}},
            "message": {
                "message_id": packet["message_id"],
                "chat_id": packet["chat_id"],
                "chat_type": "group",
                "message_type": "text",
                "content": json.dumps({"text": "@_user_1 " + packet["text"]}),
                "mentions": [{"key": "@_user_1", "id": {"open_id": packet["mentions"][0]}}],
            },
        },
    }


@pytest.mark.parametrize("changed", ["sender_type", "mention", "goal", "allowlist"])
def test_human_origin_requires_original_allowlisted_command(changed):
    from private_feishu_observation import verify_human_start

    lead = node("mac", "ubuntu")
    packet = event("[Mission private-demo] Discover independently.")
    envelope = human_envelope(packet)
    message = envelope["event"]["message"]
    if changed == "sender_type":
        envelope["event"]["sender"]["sender_type"] = "app"
    elif changed == "mention":
        message["mentions"][0]["id"]["open_id"] = "another-bot"
    elif changed == "goal":
        message["content"] = json.dumps({"text": "@_user_1 [Mission private-demo] Other goal."})
    else:
        lead["operator_ids"] = []
    with pytest.raises(ValueError, match="human group start"):
        verify_human_start(packet, envelope, lead, "private-demo", "Discover independently.")


def test_authenticated_ingress_delivery_retry_and_restart(tmp_path):
    cfg, policy = setup(tmp_path)
    bridge = PrivateBridge(cfg, policy)
    incoming = event("[Mission private-demo] Investigate the goal.")
    assert (
        bridge.inbound("mac", dict(incoming, sender_id="unauthorized"))["action"]
        == "ignore"
    )
    assert bridge.inbound("mac", incoming)["action"] == "private_queued"
    assert bridge.inbound("mac", incoming)["action"] == "private_queued"
    bridge = PrivateBridge(cfg, policy)
    seen = []

    def work(state, config):
        seen.append((state, config["mission"], config["goal"]))
        return dict(
            body="私有验收已完成。",
            native_session_id="s",
            native_turn_id="real-summary",
            evidence_sha256="a" * 64,
        )

    uuids = []

    def flaky(data):
        uuids.append(data["uuid"])
        if len(uuids) == 1:
            raise OSError("reply ACK unavailable")
        return "om_abc123"

    with pytest.raises(OSError):
        bridge.process("private-demo", work, flaky)
    bridge = PrivateBridge(cfg, policy)
    bridge.process("private-demo", work, flaky)
    bridge.process("private-demo", work, flaky)
    assert len(seen) == 1 and seen[0][1:] == ("private-demo", "Investigate the goal.")
    assert len(uuids) == 2 and uuids[0] == uuids[1]
    assert bridge.inbound("mac", incoming)["action"] == "ignore"
    with bridge.kernel.store.transaction(write=False) as db:
        job = db.execute("select * from private_group_jobs").fetchone()
        assert job["reply_id"] == "om_abc123" and job["trigger"] == "om_seed"
        assert (
            db.execute(
                "select count(*) from feishu_turns where result_hash is not null"
            ).fetchone()[0]
            == 1
        )


def test_prepared_seed_and_existing_group_missions(tmp_path):
    cfg, policy = setup(tmp_path)
    b = PrivateBridge(cfg, policy)
    normal = b.inbound("mac", event("[Mission ordinary] Ask the peer."))
    assert normal["action"] == "turn"
    seed = b.prepare_start("private-seed", "Choose a source.")
    packet = event(
        seed["text"], sender_type="app", sender_id="cli-ubuntu", message_id="om_peer"
    )
    assert b.inbound("mac", packet)["action"] == "retry"
    b.project(
        "ubuntu",
        dict(
            projection_id=seed["projection_id"],
            chat_id="oc-ubuntu",
            message_id="om_peer",
        ),
    )
    assert b.inbound("mac", packet)["action"] == "private_queued"
    with b.kernel.store.transaction(write=False) as db:
        job = db.execute("select * from private_group_jobs").fetchone()
    with pytest.raises(Rejected):
        b.result("mac", dict(attempt_id=job["attempt"]))
    assert json.loads(job["contract"])["goal"] == "Choose a source."


def test_budgeted_group_result_uses_confirmed_lead_even_without_summary(
    tmp_path, monkeypatch
):
    import private_mission as mission
    from private_feishu_service import run_private
    from test_private_cross_stage_recovery import setup as private_setup

    nodes, config = private_setup(tmp_path, slots=1)
    monkeypatch.setattr(mission, "Route", lambda cfg: nodes[cfg["hostname"]])
    result = run_private(tmp_path, config)
    observation = json.loads((tmp_path / "observation.json").read_bytes())
    assert "parent_summary" not in observation and "1 个原生回合额度" in result["body"]
    assert "研发已启动 0 次" in result["body"]
    assert (
        result["native_turn_id"]
        == observation["parent_exit"]["attempt_budget"]["attempts"][-1]["native_id"]
    )
    for node in nodes.values():
        monkeypatch.setattr(
            node,
            "invoke",
            lambda *a, **k: pytest.fail("settled budget contacted worker"),
        )
    assert run_private(tmp_path, config) == result


def test_existing_turn_cannot_be_adopted_or_moved_by_new_config(tmp_path):
    from collab_runtime.feishu_bridge import Bridge

    cfg, policy = setup(tmp_path)
    older = Bridge(cfg)
    old = event("[Mission private-old] Original gateway turn.")
    assert older.inbound("mac", old)["action"] == "turn"
    b = PrivateBridge(cfg, policy)
    assert b.inbound("mac", old)["action"] == "turn"
    fresh = event("[Mission private-new] New private goal.", message_id="om_new")
    assert b.inbound("mac", fresh)["action"] == "private_queued"
    moved = PrivateBridge(cfg, dict(policy, state_root=str(tmp_path / "changed")))
    visited = []

    def finish(state, cfg):
        visited.append(state)
        return dict(
            body="done",
            native_session_id="real-s",
            native_turn_id="real-t",
            evidence_sha256="a" * 64,
        )

    moved.process("private-new", finish, lambda _: "om_valid")
    assert visited == [Path(policy["state_root"]) / "private-new"]


@pytest.mark.parametrize(
    ("outcome", "facts", "expected"),
    [
        (
            {
                "release_blocked": "unverified_development_conditions",
                "raw_review": {"vote": {"verdict": "PASS"}},
            },
            {},
            ["审核者原生意见 PASS", "研发条件尚未核验完整", "研发未启动"],
        ),
        (
            {"release_blocked": "development_failed"},
            {"verdict": "PASS"},
            ["研发准入 PASS", "开发失败", "未进入浏览器 QA"],
        ),
        ({"release_blocked": "budget_exhausted"}, {}, ["回合额度已用尽"]),
        ({"archive_reason": "private detail"}, {}, ["调查者停止提案"]),
        (
            {"decision": {"verdict": "HOLD", "reason": "private detail"}},
            {"verdict": "HOLD"},
            ["研发准入 HOLD"],
        ),
        (
            {"release_blocked": "independent_browser_hold"},
            {"verdict": "PASS"},
            ["独立浏览器 QA 暂缓"],
        ),
        ({}, {"verdict": "PASS", "release_pass": True}, ["私有发布前验收通过"]),
    ],
)
def test_group_outcome_names_actual_stage_without_private_material(
    outcome, facts, expected
):
    from collab_runtime.store import digest
    from private_feishu_service import project_status

    outcome = {"mission": "private-a.1", **outcome}
    audit = {"child": outcome["mission"], "result_sha256": digest(outcome), **facts}
    body = project_status(audit, outcome)
    assert all(value in body for value in expected) and "private detail" not in body
    with pytest.raises(ValueError):
        project_status(audit, dict(outcome, release_blocked="tampered"))


@pytest.mark.parametrize(("fields", "expected"), [
    ({"release_blocked": "unverified_proposer_sources",
      "reason": "quote is absent from private detail"}, "引文无法在已取回的原始资料中核对"),
    ({"release_blocked": "unverified_proposer_sources",
      "reason": "unrecognized private detail"}, "原提案的证据交接未通过"),
    ({"archive_reason": "[EXISTING_SOLUTION] private detail"}, "已有方案已能满足原需求"),
    ({"decision": {"verdict": "HOLD", "reason": "[UNTESTABLE] private detail"}}, "私有环境无法独立验证必要条件"),
])
def test_frozen_group_reports_audited_evidence_gap_without_disclosing_private_text(fields, expected):
    from collab_runtime.store import digest
    from private_feishu_service import project_status

    outcome = {"mission": "private-proof.1", **fields}
    audit = dict(child=outcome["mission"], result_sha256=digest(outcome),
                 verdict=fields.get("decision", {}).get("verdict"))
    old = project_status(audit, outcome)
    report = project_status(audit, outcome, evidence_handoff=True)
    assert expected in report and "研发未启动" in report and "private detail" not in report
    assert old != report


@pytest.mark.parametrize(("reason", "expected"), [
    ("quote supplement has no remaining budget", "补正引文所需的评审回合额度已用尽"),
    ("quote supplement ended without a valid native response", "原评审者未交回有效的引文补正回执"),
    ("quote supplement changed the frozen vote or revision", "引文补正改变了已冻结的评审意见或版本"),
    ("quote supplement did not establish a literal primary request quote", "补交的引文无法在原始需求中逐字核对"),
    ("quote supplement was stopped by the original reviewer", "原评审者停止补正引文"),
    ("quote supplement was withdrawn by the original reviewer", "原评审者补正引文时撤回了准入意见"),
])
def test_quote_correction_reports_the_specific_stop_without_private_text(reason, expected):
    from collab_runtime.store import digest
    from private_feishu_service import project_status

    outcome = dict(mission="case.1", development_starts=0, raw_review={"verdict": "PASS"},
                   release_blocked="unverified_new_opportunity", reason=reason)
    audit = dict(child=outcome["mission"], result_sha256=digest(outcome))
    status = project_status(audit, outcome, evidence_handoff=True)
    assert expected in status and "研发未启动" in status


def test_effective_hold_by_original_reviewer_names_the_quote_withdrawal_without_disclosing_private_reason():
    from collab_runtime.store import digest
    from private_feishu_service import project_status

    mission = "private-goal.1"
    decision = dict(verdict="HOLD", reason="private source detail",
                    review_attempt="turn:" + digest([mission, "independent-review-quote"]))
    outcome = dict(mission=mission, decision=decision, development_starts=0)
    audit = dict(child=mission, verdict="HOLD", result_sha256=digest(outcome))
    body = project_status(audit, outcome, evidence_handoff=True)
    assert "原评审者补正引文时撤回了准入意见" in body and "研发未启动" in body
    assert "private source detail" not in body
