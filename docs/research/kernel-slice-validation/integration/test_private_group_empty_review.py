"""An empty review must terminate or resume through the original group callback."""
import json
from pathlib import Path
import sqlite3

import pytest

from collab_runtime.store import digest
import private_mission
from private_feishu_service import PrivateBridge, run_private
from private_group_rounds import verified_rounds
from private_mission_transport import identity
from test_private_feishu_service import event, setup
from test_private_group_evidence_preflight import StackQuestionStation
from test_private_group_source_supplement import setup_routes


class EmptyReviewStation(StackQuestionStation):
    def __init__(self, node, lost_retry):
        super().__init__(node, True)
        self.review_sends = []
        self.lost_retry = lost_retry
        self.query_misses = 0

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        if "review_packet" not in packet["payload"]:
            return super().invoke(argv, **kwargs)
        if "--query-only" not in argv:
            self.review_sends.append(packet)
        if self.lost_retry and packet["attempt"] == "turn:" + digest([packet["mission"], "independent-review-empty-retry"]):
            self.query_misses += int("--query-only" in argv)
            raise TimeoutError("simulated unavailable review receipt")
        turn = "native-" + packet["attempt"]
        wire = dict(round=1, http_status=200, finish_reason="stop", visible_bytes=0, visible_sha256=None,
                    tool_calls=False, returned_reasoning=True, reasoning_tokens=538, provider_response_id=turn,
                    provider_usage=dict(completion_tokens=539, reasoning_tokens=538))
        receipt = dict(identity(packet), status="failed", mode="closed", hostname=self.config["hostname"],
                       source_sha256=self.config["sha256"], fingerprint=digest([packet, "closed"]),
                       native_id=turn, captures=[], native_completed=False, native_exit_reason="unspecified",
                       max_reads=0, native_entry="AIAgent.run_conversation", finished_at="2026-11-22", usage=None,
                       native_id_kind="turn", model_mode="live_configured_provider", receipt_replay=False,
                       error="RuntimeError", detail="native turn unspecified", provider_requests=[wire],
                       turns=[dict(turn_id=turn, native_completed=False, native_exit_reason="unspecified", response=None)])
        return json.dumps(receipt).encode()


@pytest.mark.parametrize("lost_retry", [False, True])
def test_empty_review_returns_one_failed_reply_to_the_seed_and_closes_all_rounds(tmp_path, monkeypatch, lost_retry):
    _, template = setup_routes(monkeypatch, "index")
    routes = {n: EmptyReviewStation(n, lost_retry) for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    template.update(group_stack_question_identity_v1=True, group_primary_evidence_identity_v1=True,
                    group_evidence_handoff_v1=True, group_review_quote_repair_v1=True,
                    group_review_evidence_handoff_v2=True, group_ledger_summary_v1=True,
                    group_empty_review_retry_v1=True, public_request_channels=[dict(url=StackQuestionStation.index)],
                    group_opportunity_rounds_v1=dict(additional_rounds=2))
    config, policy = setup(tmp_path)
    Path(policy["template"]).write_text(json.dumps(template))
    bridge = PrivateBridge(config, policy)
    mission = "private-empty-review"
    seed = bridge.prepare_start(mission, "Discover independently.")
    incoming = event(seed["text"], sender_type="app", sender_id="cli-ubuntu", message_id="om_peer")
    bridge.project("ubuntu", dict(projection_id=seed["projection_id"], chat_id="oc-ubuntu", message_id="om_peer"))
    assert bridge.inbound("mac", incoming)["action"] == "private_queued"
    deliveries = []

    def reply(message):
        deliveries.append(message)
        return "om_abc123"

    if lost_retry:
        for _ in range(2):  # submission, then the first query-only reconciliation
            with pytest.raises(RuntimeError, match="reconciliation"):
                bridge.process(mission, run_private, reply)
            assert not deliveries
            bridge = PrivateBridge(config, policy)
    bridge.process(mission, run_private, reply)
    assert routes["mac"].query_misses == (2 if lost_retry else 0)
    with bridge.kernel.store.transaction(write=False) as db:
        state = Path(db.execute("SELECT directory FROM private_group_storage WHERE mission=?", (mission,)).fetchone()[0])
        job = db.execute("SELECT completion,failures,reply_id FROM private_group_jobs WHERE mission=?", (mission,)).fetchone()
        terminal, = db.execute("SELECT details FROM journal WHERE mission=? AND event='feishu_native_result'", (mission,)).fetchall()
        assert json.loads(terminal[0])["action"] == "failed"
    completion = json.loads(job["completion"])
    assert (job["failures"], job["reply_id"]) == (0, "om_abc123")
    assert "review_failure" in completion and "独立评审" in completion["body"] and "未" in completion["body"]
    assert completion["review_failure"]["reason"] == ("retry_unconfirmed" if lost_retry else "retry_empty")
    assert len(deliveries) == 1 and deliveries[0]["trigger"] == "om_peer" and deliveries[0]["text"] == completion["body"]
    assert len(routes["mac"].review_sends) == 2 and not routes["ubuntu"].review_sends
    original, retry = routes["mac"].review_sends
    assert retry["attempt"] != original["attempt"]
    assert retry["payload"]["review_packet"] == original["payload"]["review_packet"]
    assert not any("children" in p for p in routes["mac"].submitted)
    verified, _ = verified_rounds(state, json.loads((state/"contract.json").read_bytes()), completion)
    assert len(verified["results"]) == 1
    with sqlite3.connect(state / "mission.sqlite") as db:
        for table in ("native_review_decisions", "native_development_attempts", "release_candidates", "release_acceptance"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
    bridge = PrivateBridge(config, policy)
    assert bridge.inbound("mac", dict(incoming, delivery_nonce="fedcba9876543210"))["action"] == "ignore"
    bridge.process(mission, lambda *a: pytest.fail("duplicate work"), lambda *a: pytest.fail("duplicate group reply"))


def test_truthy_non_boolean_cannot_authorize_review_retry(tmp_path, monkeypatch):
    _, cfg = setup_routes(monkeypatch, "stop")
    cfg.update(group_empty_review_retry_v1="yes", group_ledger_summary_v1=True)
    with pytest.raises(ValueError, match="group_empty_review_retry_v1"):
        private_mission.run_contract(tmp_path, cfg)
    assert not (tmp_path / "mission.sqlite").exists()
