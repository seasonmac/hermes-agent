"""A terminal planning failure must reach the original group once with a verifiable receipt."""
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

import private_mission
from collab_runtime.store import digest
from private_feishu_observation import export
from private_feishu_service import PrivateBridge, run_private
from private_mission_transport import NativeTurnFailed, identity
from test_private_feishu_service import event, human_envelope, setup
from test_private_mission import RecordedGateway


class PlanningGateway(RecordedGateway):
    failure = None

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        correction = packet["payload"].get("plan_owner_revision") is True
        if correction:
            self.calls.append("--query-only" in argv)
        if correction and self.failure == "unknown":
            raise TimeoutError("terminal receipt unavailable")
        assignment = {"objective": "Private objective"}
        if correction:
            assignment["owner"] = "mac"
        answer = json.dumps({"assignments": [assignment],
                             "rationale": "Private rationale"})
        turn = "native-" + packet["attempt"]
        mode = "public_research" if packet["payload"].get("public_request_channels") else "closed"
        reason = "text_response(finish_reason=stop)"
        receipt = dict(
            identity(packet), status="completed", hostname=self.config["hostname"],
            source_sha256=self.config["sha256"], native_id=turn, captures=[], mode=mode,
            fingerprint=digest([packet, mode]),
            usage={"total_tokens": 1}, native_completed=True, native_exit_reason=reason,
            turns=[dict(turn_id=turn, response=answer, native_completed=True, native_exit_reason=reason)],
            provider_requests=[dict(round=1, body_sent=True, http_status=200, finish_reason="stop",
                                    visible_sha256=hashlib.sha256(answer.encode()).hexdigest())],
            final_response=answer,
        )
        if correction and self.failure == "failed":
            detail = "final object lacks required fields in the frozen response contract"
            receipt.pop("final_response")
            receipt.update(status="failed", error="ValueError", detail="native response contract: " + detail)
            receipt["turns"][0]["format_error"] = detail
        if correction and self.failure == "length":
            receipt.pop("final_response")
            receipt.update(status="failed", error="RuntimeError", native_completed=False,
                           native_exit_reason="provider_output_limit", usage=None, usage_status="unknown")
            receipt["turns"][0].update(native_completed=False, native_exit_reason="provider_output_limit", response=None)
            receipt["provider_requests"][0]["finish_reason"] = "length"
        if correction and self.failure == "no_turn":
            receipt.pop("native_id")
            receipt.pop("final_response")
            receipt.update(status="failed", error="ProviderError", turns=[], usage=None)
        return json.dumps(receipt).encode()


def queued(tmp_path, monkeypatch, slots, extra, failure):
    cfg, policy = setup(tmp_path)
    routes = {n: PlanningGateway(n) for n in ("mac", "ubuntu")}
    routes["mac"].failure = failure
    monkeypatch.setattr(private_mission, "Route", lambda route: routes[route["hostname"]])
    template = dict(
        lead="mac", slots=slots, planner_research=True, group_goal_research_v1=True,
        group_plan_owner_repair_v1=True, public_request_channels=[{"url": "https://example.org/index"}],
        nodes={node: route.config for node, route in routes.items()},
    )
    if extra:
        template["group_opportunity_rounds_v1"] = {"additional_rounds": 2}
    Path(policy["template"]).write_text(json.dumps(template))
    bridge = PrivateBridge(cfg, policy)
    mid = "private-plan"
    incoming = event(f"[Mission {mid}] Discover independently.")
    assert bridge.inbound("mac", incoming)["action"] == "private_queued"

    return cfg, policy, routes, bridge, mid, incoming


@pytest.mark.parametrize(("slots", "reason", "attempts", "extra", "failure"), [
    (1, "plan_owner_revision_budget_exhausted", 1, False, None),
    (3, "plan_owner_revision_invalid", 2, True, None),
    (3, "plan_owner_revision_failed", 2, False, "failed"),
    (3, "plan_owner_revision_failed", 2, True, "length"),
])
def test_terminal_planning_error_replies_to_original_message_and_replays_offline(
    tmp_path, monkeypatch, slots, reason, attempts, extra, failure
):
    cfg, policy, routes, bridge, mid, incoming = queued(tmp_path, monkeypatch, slots, extra, failure)

    deliveries = []
    def send(post):
        deliveries.append(post)
        if len(deliveries) == 1:
            raise OSError("ACK lost after send")
        return "om_groupack"

    with pytest.raises(OSError, match="ACK lost"):
        bridge.process(mid, run_private, send)
    reopened = PrivateBridge(cfg, policy)
    def disabled(*args, **kwargs):
        pytest.fail("settled private work dispatched again")
    reopened.process(mid, disabled, send)
    reopened.process(mid, disabled, disabled)
    detail = {"plan_owner_revision_invalid": "负责人仍不是指定同伴",
              "plan_owner_revision_failed": "输出格式",
              "plan_owner_revision_budget_exhausted": "额度已用尽"}[reason]
    if failure == "length":
        detail = "模型输出上限"
    assert detail in deliveries[0]["text"]
    assert len(deliveries) == 2 and deliveries[0] == deliveries[1]
    assert deliveries[0]["trigger"] == "om_seed" and "规划" in deliveries[0]["text"]
    assert "研发未启动" in deliveries[0]["text"] and "Private objective" not in deliveries[0]["text"]
    assert reopened.inbound("mac", incoming)["action"] == "ignore"
    root = Path(policy["state_root"]) / mid
    assert not (root / "opportunity-round-1").exists()
    with reopened.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT state FROM attempts").fetchone()[0] == "failed"
    gateway = tmp_path / "gateway.sqlite"
    with sqlite3.connect(gateway) as db:
        db.execute("CREATE TABLE observed(trigger, packet, nonce, ready, envelope)")
        db.execute("INSERT INTO observed VALUES(?,?,?,?,?)", (incoming["message_id"], json.dumps(incoming),
                   incoming["delivery_nonce"], 1, json.dumps(human_envelope(incoming))))
    proof = export(cfg, policy, gateway, mid)
    if failure == "length":
        assert proof["ledgers"][0]["attempts"][-1]["reported_tokens"] is None
        assert proof["ledgers"][0]["totals"]["unreported_usage_attempts"] == 1
    failure = proof["planner_failure"]
    assert failure["reason"] == reason and proof["final_group_reply_count"] == 1
    assert len(proof["ledgers"]) == 1 and len(proof["ledgers"][0]["attempts"]) == attempts
    assert proof["cold_replay"]["same_sql_dump"] and proof["independently_audited_projects"] == []
    last = failure.get("revision_attempt", failure["original_attempt"])
    path = root / "receipts" / (digest(last) + ".json")
    receipt = json.loads(path.read_bytes())
    path.write_text(json.dumps(dict(receipt, source_sha256="replaced")))
    with pytest.raises(ValueError):
        export(cfg, policy, gateway, mid)

@pytest.mark.parametrize(("failure", "error"), [("unknown", TimeoutError), ("no_turn", NativeTurnFailed)])
def test_uncertain_revision_stays_open_until_its_native_receipt_is_known(tmp_path, monkeypatch, failure, error):
    _, _, routes, bridge, mid, _ = queued(tmp_path, monkeypatch, slots=3, extra=True, failure=failure)
    sent = []
    def reply(post):
        sent.append(post)
        return "om_settled"
    with pytest.raises(error):
        bridge.process(mid, run_private, reply)
    with bridge.kernel.store.transaction(write=False) as db:
        job = db.execute("SELECT completion,reply_id FROM private_group_jobs").fetchone()
        assert tuple(job) == (None, None) and not sent
    routes["mac"].failure = None
    bridge.process(mid, run_private, reply)
    assert len(sent) == 1 and "规划中止" in sent[0]["text"]
    assert routes["mac"].calls == [False, True]
