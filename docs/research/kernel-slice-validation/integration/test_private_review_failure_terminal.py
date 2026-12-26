"""Verified empty independent reviews stop the whole grant without a summary turn."""
import json
import sqlite3

import pytest

from collab_runtime.store import digest
from private_feishu_service import run_private
from private_group_rounds import verified_rounds
from private_mission_transport import NativeTurnFailed, identity
from test_private_group_source_supplement import setup_routes


@pytest.mark.parametrize(("scenario", "failure_round", "original_output_limited"), [
    ("index", 1, False), ("previous", 2, False), ("challenge-fetch", 1, False), ("previous", 2, True),
])
def test_review_exhaustion_ends_remaining_rounds_and_replays_without_a_vote(
        tmp_path, monkeypatch, scenario, failure_round, original_output_limited):
    routes, cfg = setup_routes(monkeypatch, scenario)
    cfg.update(group_empty_review_retry_v1=True, group_ledger_summary_v1=True,
               group_opportunity_rounds_v1={"additional_rounds": 2})
    if scenario == "challenge-fetch":
        cfg["independent_stop_review_v1"] = {"slots": 4}
    mac = routes["mac"]
    receive = mac.receipt
    def unavailable(packet, *, submit):
        if "review_packet" not in packet["payload"]:
            return receive(packet, submit=submit)
        if submit:
            mac.sent.append(packet)
        native = "turn-" + packet["attempt"]
        original = packet["attempt"] == "turn:" + digest([packet["mission"], "independent-review"])
        output_limited = original and original_output_limited
        exit_reason = "interrupted_during_api_call" if output_limited else "unspecified"
        finish_reason = "length" if output_limited else "stop"
        receipt = dict(identity(packet), status="failed", detail=f"native turn {exit_reason}", error="RuntimeError",
                       source_sha256=mac.config["sha256"], hostname="mac", mode="closed",
                       fingerprint=digest([packet, "closed"]), captures=[], native_id=native,
                       native_completed=False, native_exit_reason=exit_reason, native_id_kind="turn",
                       max_reads=0, native_entry="AIAgent.run_conversation", finished_at="2026-11-22T04:21:06Z",
                       turns=[dict(turn_id=native, native_completed=False, native_exit_reason=exit_reason, response=None)],
                       provider_requests=[dict(round=1, body_sent="2026-11-22T04:15:37Z", http_status=200, provider_response_id=native,
                                               tool_calls=False, finish_reason=finish_reason, visible_bytes=0, visible_sha256=None,
                                               reasoning_tokens=538, returned_reasoning=True)],
                       usage={"total_tokens": 17568}, usage_status="reported", receipt_replay=not submit)
        raise NativeTurnFailed(receipt)

    monkeypatch.setattr(mac, "receipt", unavailable)
    monkeypatch.setattr(mac, "query_terminal", lambda packet, *, mode: unavailable(packet, submit=False))
    state = tmp_path / "origin"
    result = run_private(state, cfg)
    chain, states = verified_rounds(state, cfg, result)
    assert len(chain["results"]) == failure_round
    assert result["review_failure"]["reviewer"] == "mac"
    assert len(result["review_failure"]["attempts"]) == 2
    assert "未取得独立意见" in result["body"]
    terminal, _ = states[-1]
    round_record = json.loads((terminal / "group-round-result.json").read_bytes())
    child, = round_record["ledger_facts"]["projects"]
    assert child["independent_opinion"] is None and child["admission"] == "not_admitted"
    assert child["development_starts"] == 0 and child["private_preflight"] == "not_run"
    last = terminal.with_name(terminal.name + ".stop-review") if scenario == "challenge-fetch" else terminal
    from private_mission_observation import report
    audited_child, = report(last)["projects"]
    assert audited_child["review_failure"] == result["review_failure"]
    with sqlite3.connect(last / "mission.sqlite") as db:
        assert db.execute("SELECT count(*) FROM attempts WHERE step='summary'").fetchone()[0] == 0
        for table in ("native_review_decisions", "native_development_attempts", "release_candidates", "release_acceptance"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
    for route in routes.values():
        monkeypatch.setattr(route, "receipt", lambda *args, **kw: pytest.fail("submitted after technical stop"))
    assert run_private(state, cfg) == result
    with pytest.raises(ValueError):
        verified_rounds(state, cfg, dict(result, body="HOLD"))
