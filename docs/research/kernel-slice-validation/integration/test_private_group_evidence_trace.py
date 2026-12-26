from collab_runtime.store import digest

from private_feishu_observation import native_evidence_trace
from private_mission_transport import submission_receipt_digest


def test_native_receipt_trace_distinguishes_peer_reads_from_handed_off_evidence():
    url = "https://public.example/question?record=1"
    receipt = {"captures": [
        {"url": url, "status": 200, "sha256": "a" * 64, "bytes": 31, "truncated": True},
        {"requested_url": "https://public.example/failed", "status": 403, "error": "denied"},
    ], "receipt_replay": True}
    handoff = {"plan_attempt": "plan", "receipt_sha256": "b" * 64, "captures": ["earlier evidence"]}
    trace = native_evidence_trace("peer", {"parent_source_evidence": handoff}, receipt)
    assert trace == {
        "attempt_id": "peer", "submission_sha256": submission_receipt_digest(receipt),
        "parent_plan": {"attempt_id": "plan", "submission_sha256": "b" * 64},
        "successful_reads": [{"url_sha256": digest(url), "content_sha256": "a" * 64,
                              "bytes": 31, "truncated": True}],
    }
