"""Offline native-loop contracts for frozen proposer rechecks."""
from contextlib import chdir
import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import native_mission_worker as worker
from private_evidence_handoff import EvidenceGap, capture_set
from private_mission_transport import NativeTurnFailed


URLS = [f"https://source.example/evidence/{n}" for n in range(1, 4)]
INITIAL = '{"action":"read_index","ids":[1,2]}'
REMAINING = '{"action":"read_index","ids":[3]}'
STOP = '{"stop_reason":"I could not establish the request from the assigned sources."}'
EVIDENCE = {
    "proposal_sha256": "example-pin", "observations": [], "counterevidence": [], "unresolved": [],
}
LIMITS = dict(max_reads=3, max_turns=5, final_shapes=[list(EVIDENCE), ["stop_reason"]])


def final(citation_ids):
    return json.dumps(dict(EVIDENCE, observations=[dict(url=URLS[point - 1]) for point in citation_ids]))


def native_recheck(tmp_path, answers, *, enabled=True, unavailable=False, wire_failure=None):
    (tmp_path / "profile" / "hermes").mkdir(parents=True)
    limits = dict(LIMITS, require_assigned_read_attempts=True) if enabled else LIMITS
    receipt = {"session_id": "native-session"}
    packet = {"payload": {"worker_limits": limits, "numbered_index_urls": URLS}}
    trace = SimpleNamespace(records=[], measured=lambda: False)
    trace.start = lambda: trace.records.append({})
    prompts = []
    requests = []

    def reply(*, user_message, **_):
        index = len(trace.records) - 1
        prompts.append(json.loads(user_message))
        raw = answers[index]
        normal = raw is not None
        trace.records[-1].update(round=index + 1, http_status=200, finish_reason="stop",
                                 visible_sha256=worker.digest(raw.encode()) if raw else None)
        if not normal:
            trace.records[-1].update(wire_failure)
        return dict(turn_id=str(index), completed=normal,
                    turn_exit_reason="text_response(stop)" if normal else None,
                    final_response=raw, messages=[])

    def fetch(url, folder, *, exact_api, follow_redirects, numbered_index):
        assert folder == tmp_path and not exact_api and not follow_redirects and numbered_index
        requests.append(url)
        if unavailable and url == URLS[2]:
            return dict(requested_url=url, error="LookupError")
        return dict(requested_url=url, url=url, status=200, bytes=1, truncated=False,
                    sha256=worker.digest(b"x"), text="x")

    agent = SimpleNamespace(tools=[], valid_tool_names=set(), session_id="native-session",
                            run_conversation=reply, close=lambda: None)
    modules = {"run_agent": SimpleNamespace(AIAgent=lambda **_: agent),
               "hermes_cli": SimpleNamespace(env_loader=SimpleNamespace(load_hermes_dotenv=lambda: None))}
    config = dict(model="glm-5.2", provider="offline-test", base_url="https://model.example")
    args = SimpleNamespace(repo=tmp_path, closed=False, dependencies=None)
    worker.store(tmp_path / "packet.json", packet)
    worker.store(tmp_path / "progress.json", receipt)
    with (chdir(tmp_path), patch.object(sys, "path", list(sys.path)), patch.object(sys, "addaudithook"),
          patch.dict(sys.modules, modules), patch.object(worker, "profile_model", return_value=config),
          patch.object(worker, "ProviderEvidence", return_value=trace), patch.object(worker, "public_page", side_effect=fetch)):
        worker.execute_child(args, tmp_path)
    return worker.read(tmp_path / "progress.json"), prompts, requests


@pytest.mark.parametrize("early_ids", [[1, 2], [1, 1, 2, 2]])
def test_real_recheck_response_shapes_keep_the_third_read_available(tmp_path, early_ids):
    # The two archived transcripts first asked for IDs 1/2, then used these masked citation shapes.
    accepted = final([1, 2, 3])
    receipt, prompts, sent = native_recheck(tmp_path, [INITIAL, final(early_ids), REMAINING, accepted])
    assert receipt["final_response"] == accepted and receipt["format_repairs"] == 1
    assert len(receipt["provider_requests"]) == 4 and sent == URLS
    assert prompts[1]["runtime_limits"]["read_index"]["pending_ids"] == [3]
    assert prompts[2]["runtime_limits"]["read_index"]["pending_ids"] == [3]
    assert prompts[2]["runtime_limits"]["public_reads_available"] == 1
    assert prompts[3]["runtime_limits"]["read_index"]["pending_ids"] == []
    assert receipt["turns"][1]["response"] == final(early_ids)


def test_repeated_final_terminates_without_a_get_or_a_completed_result(tmp_path):
    early = final([1, 2])
    observed, _, _ = native_recheck(tmp_path, [INITIAL, early, early])
    assert observed["status"] == "failed" and "final_response" not in observed
    assert observed["detail"].startswith("native response contract: missing assigned read attempts for IDs [3]")
    assert NativeTurnFailed(observed).native_id == observed["native_id"]
    assert [turn["response"] for turn in observed["turns"]] == [INITIAL, early, early]
    assert len(observed["provider_requests"]) == 3
    assert [c["requested_url"] for c in observed["captures"]] == URLS[:2]
    guard = worker.RoundLimits(dict(LIMITS, require_assigned_read_attempts=True), False, numbered_indexes=URLS)
    assert guard.available_reads(4, observed["captures"]) == 0
    with pytest.raises(ValueError, match="assigned read attempts"):
        guard.classify(early, 4, observed["captures"])
    assert guard.classify(STOP, 4, observed["captures"]) is None


def test_author_can_stop_after_a_partial_read_without_a_repair(tmp_path):
    receipt, prompts, sent = native_recheck(tmp_path, [INITIAL, STOP])
    assert receipt["final_response"] == STOP and receipt["format_repairs"] == 0
    assert sent == URLS[:2]
    assert prompts[1]["runtime_limits"]["read_index"]["pending_ids"] == [3]


def test_attempted_unavailable_source_does_not_become_exact_evidence(tmp_path):
    receipt, prompts, sent = native_recheck(tmp_path, [INITIAL, REMAINING, final([1, 2, 3])], unavailable=True)
    assert [c["requested_url"] for c in receipt["captures"]] == sent == URLS
    assert prompts[2]["runtime_limits"]["read_index"]["pending_ids"] == []
    assert prompts[2]["untrusted_public_sources"][-1]["error"] == "LookupError"
    with pytest.raises(EvidenceGap, match="unavailable|LookupError|not return|status None"):
        capture_set(URLS, receipt, lambda _: b"x", only_listed=True)


@pytest.mark.parametrize("wire_failure", [dict(http_status=200, finish_reason="length"),
                                          dict(http_status=200, finish_reason="stop"),
                                          dict(http_status=503, finish_reason=None)])
def test_provider_failure_keeps_no_final_and_dispatches_no_pending_source(tmp_path, wire_failure):
    receipt, _, sent = native_recheck(tmp_path, [INITIAL, None], wire_failure=wire_failure)
    assert receipt["status"] == "failed" and receipt["error"] == "RuntimeError"
    assert "final_response" not in receipt and len(receipt["provider_requests"]) == 2
    assert sent == URLS[:2] and receipt["turns"][-1]["native_completed"] is False


def test_legacy_recheck_retains_original_decision_and_prompt(tmp_path):
    early = final([1, 2])
    receipt, prompts, sent = native_recheck(tmp_path, [INITIAL, early], enabled=False)
    assert receipt["final_response"] == early and receipt["format_repairs"] == 0
    assert sent == URLS[:2]
    assert "pending_ids" not in prompts[1]["runtime_limits"]["read_index"]


def test_assigned_read_mode_rejects_other_actions_and_unusable_contracts():
    guard = worker.RoundLimits(dict(LIMITS, require_assigned_read_attempts=True), False, numbered_indexes=URLS)
    with pytest.raises(ValueError, match="assigned.*read_index"):
        guard.classify('{"action":"read_public","urls":["https://source.example/evidence/1"]}', 0, [])
    with pytest.raises(ValueError, match="assigned"):
        worker.RoundLimits(dict(LIMITS, require_assigned_read_attempts=False), False, numbered_indexes=URLS)
    with pytest.raises(ValueError, match="assigned"):
        worker.RoundLimits(dict(LIMITS, require_assigned_read_attempts=True, max_reads=2), False, numbered_indexes=URLS)
