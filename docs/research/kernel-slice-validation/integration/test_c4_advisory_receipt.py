"""Check original C4 worker evidence and provider accounting before interpretation."""

from dataclasses import replace
from hashlib import sha256
import json

import pytest

from c4_advisory_wire import AdvisoryWirePolicy
from c4_advisory_worker import _stage
from collab_runtime.store import digest
from private_mission_transport import identity
from test_c4_advisory_worker import _run, configured


PACKET = {
    "mission": "original-mission", "attempt": "original-attempt", "binding": "router",
    "payload": {
        "action": "suggest_request_recipient", "request_id": "original-request",
        "body": "Find an independent reviewer", "candidate_members": ["alice", "bob"], "messages": [],
    },
}
HOST = "approved-host"
SOURCE = "1" * 64
PROVIDER = "approved-provider"
POLICY = AdvisoryWirePolicy(
    "https://provider.invalid/v1/chat/completions", "glm-5.2", "2" * 64, "3" * 64, 20,
    completion_field="max_tokens", reasoning_parameters=(("enable_thinking", False),),
)
STARTED = "2026-11-23T08:00:00.000000+00:00"
ENTERED = "2026-11-23T08:00:01.000000+00:00"
RECEIVED = "2026-11-23T08:00:02.000000+00:00"
FINISHED = "2026-11-23T08:00:03.000000+00:00"
ANSWER = '{"request_id":"original-request","recipient":"bob","reason":"independent reviewer"}'


def raw(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()


def answer_digest(response):
    return sha256(response.strip().encode()).hexdigest()


def wire_receipt():
    staged = _stage(PACKET, {"packet_sha256": digest(PACKET)})
    usage = {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}
    return {
        **identity(staged), "fingerprint": digest([staged, "closed"]),
        "mode": "closed", "hostname": HOST, "source_sha256": SOURCE,
        "native_entry": "AIAgent.run_conversation", "model_mode": "live_configured_provider",
        "provider": PROVIDER, "model": POLICY.model, "status": "completed",
        "started_at": STARTED, "finished_at": FINISHED, "receipt_replay": False,
        "max_turns": 1, "max_reads": 0, "format_repairs": 0, "captures": [],
        "native_id": "original-turn", "native_id_kind": "turn",
        "native_completed": True, "native_exit_reason": "text_response(1)",
        "final_response": ANSWER, "usage": {**usage, "api_calls": 1}, "usage_status": "reported",
        "turns": [{
            "turn_id": "original-turn", "at": FINISHED, "native_completed": True,
            "native_exit_reason": "text_response(1)", "response": ANSWER,
            "usage_cumulative": {**usage, "api_calls": 1},
        }],
        "provider_requests": [{
            "round": 1, "transport_entered": ENTERED, "headers_received": RECEIVED,
            "request_model": POLICY.model, "response_format": {"type": "json_object"},
            "reasoning_parameters": {"enable_thinking": False}, "output_token_cap": 8,
            "http_status": 200, "provider_response_id": "approved-provider-reply",
            "finish_reason": "stop", "tool_calls": False, "visible_sha256": answer_digest(ANSWER),
            "visible_bytes": len(ANSWER.encode()), "provider_usage": usage,
            "advisory_budget": {
                "total_cap": 20, "input_tokens_bound": 12, "completion_cap": 8,
                "input_sha256": "4" * 64, "body_sha256": "5" * 64,
                "renderer_sha256": POLICY.renderer_sha256, "counter_sha256": POLICY.counter_sha256,
            },
        }],
    }


def verify(evidence, *, packet=PACKET, expected_native_id=None, **scope_changes):
    from c4_advisory_receipt import AdvisoryReceiptScope, verify_advisory_receipt

    scope = replace(
        AdvisoryReceiptScope(digest(PACKET), HOST, SOURCE, PROVIDER, POLICY), **scope_changes
    )
    return verify_advisory_receipt(
        evidence if type(evidence) is bytes else raw(evidence), original_packet=packet,
        scope=scope, expected_native_id=expected_native_id,
    )


def test_normalizes_only_original_advice_and_provider_counts():
    original = wire_receipt()
    verified = verify(original, expected_native_id="original-turn")
    assert verified.status == "completed"
    assert verified.native_id == "original-turn"
    assert verified.session_id == original["session_id"]
    assert verified.receipt_sha256 == sha256(raw(original)).hexdigest()
    assert verified.provider_response_id == "approved-provider-reply"
    assert verified.usage == {"input_tokens": 11, "output_tokens": 4, "total_tokens": 15}
    assert verified.result == {
        "completed": True, "final_response": ANSWER,
        "messages": [{"role": "assistant", "content": ANSWER}],
    }


def test_actual_sealed_worker_stdout_and_cold_lookup_normalize(configured):
    from c4_advisory_receipt import AdvisoryReceiptScope, verify_advisory_receipt

    _, _, packet, authority = configured
    policy = {**authority["policy"], "reasoning_parameters": (("enable_thinking", False),)}
    scope = AdvisoryReceiptScope(
        authority["packet_sha256"], authority["hostname"], authority["worker"]["sha256"],
        authority["provider"], AdvisoryWirePolicy(**policy),
    )
    first = _run(configured)
    assert first.returncode == 0, first.stderr.decode()
    cold = _run(configured, query=True)
    assert cold.returncode == 0, cold.stderr.decode()
    start = verify_advisory_receipt(first.stdout, original_packet=packet, scope=scope)
    replay = verify_advisory_receipt(
        cold.stdout, original_packet=packet, scope=scope, expected_native_id=start.native_id
    )
    assert (replay.status, replay.native_id) == ("completed", "native-fixture-turn")
    assert start.result == replay.result
    assert start.usage == replay.usage == {"input_tokens": 4, "output_tokens": 6, "total_tokens": 10}


@pytest.mark.parametrize(
    "field",
    ["mission", "attempt", "binding", "fingerprint", "payload_hash", "session_id", "source_sha256", "hostname", "mode"],
)
def test_foreign_durable_identity_is_refused(field):
    evidence = wire_receipt()
    evidence[field] = "different"
    with pytest.raises(ValueError):
        verify(evidence)


def test_different_original_request_or_known_native_turn_refuses_usage():
    packet = {**PACKET, "payload": {**PACKET["payload"], "body": "another request"}}
    with pytest.raises(ValueError):
        verify(wire_receipt(), packet=packet)
    with pytest.raises(ValueError):
        verify(wire_receipt(), expected_native_id="foreign-turn")


@pytest.mark.parametrize(
    "change",
    ["response", "response_digest", "incomplete", "multi_turn", "captures", "output_scope",
     "legacy_function", "provider_bounds", "provider_identity", "usage_projection",
     "duplicate_api_calls", "foreign_turn_time"],
)
def test_malformed_terminal_proof_never_supplies_advice(change):
    evidence = wire_receipt()
    wire, = evidence["provider_requests"]
    if change == "response":
        evidence["turns"][0]["response"] = "does not match durable final response"
    elif change == "response_digest":
        wire["visible_sha256"] = "6" * 64
    elif change == "incomplete":
        evidence["native_completed"] = False
    elif change == "multi_turn":
        evidence["turns"].append(evidence["turns"][0].copy())
    elif change == "captures":
        evidence["captures"] = [{"source": "outside C4"}]
    elif change in {"output_scope", "legacy_function"}:
        answer = (
            ANSWER.replace('"bob"', '"foreign"') if change == "output_scope"
            else ANSWER[:-1] + ',"function_call":"none"}'
        )
        evidence["final_response"] = evidence["turns"][0]["response"] = answer
        wire.update(visible_sha256=answer_digest(answer), visible_bytes=len(answer.encode()))
    elif change == "provider_bounds":
        wire["advisory_budget"]["renderer_sha256"] = "6" * 64
    elif change == "provider_identity":
        evidence["provider"] = "other-provider"
    elif change == "duplicate_api_calls":
        evidence["usage"]["api_calls"] = evidence["turns"][0]["usage_cumulative"]["api_calls"] = 2
    elif change == "foreign_turn_time":
        evidence["turns"][0]["at"] = STARTED
    else:
        evidence["usage"]["total_tokens"] = 14
    verified = verify(evidence)
    assert verified.status == "unknown" and verified.result is None
    if change in {"multi_turn", "captures", "provider_bounds", "provider_identity"}:
        assert verified.usage is None


@pytest.mark.parametrize("amount", [19, 49, (1 << 63) + 3])
def test_failed_receipt_retains_exact_sidecar_usage_even_without_native_turn(amount):
    evidence = wire_receipt()
    wire, = evidence["provider_requests"]
    evidence.update(status="failed", usage=None, usage_status="unknown", turns=[])
    for key in ("native_id", "native_id_kind", "native_completed", "native_exit_reason", "final_response"):
        evidence.pop(key)
    wire["provider_usage"] = {"prompt_tokens": 11, "completion_tokens": amount - 11, "total_tokens": amount}
    wire.pop("visible_sha256")
    verified = verify(evidence)
    assert verified.status == "unknown" and verified.native_id is None and verified.result is None
    assert verified.usage == {"input_tokens": 11, "output_tokens": amount - 11, "total_tokens": amount}
    assert verified.provider_response_id == "approved-provider-reply"


@pytest.mark.parametrize(
    "usage",
    [
        None, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        {"prompt_tokens": True, "completion_tokens": 3, "total_tokens": 4},
        {"prompt_tokens": 2, "completion_tokens": 4, "total_tokens": 5},
    ],
)
def test_no_provider_usage_is_inferred_from_native_counters(usage):
    evidence = wire_receipt()
    evidence["provider_requests"][0]["provider_usage"] = usage
    result = verify(evidence)
    assert result.status == "unknown" and result.usage is None and result.result is None


def test_missing_and_early_status_do_not_invent_worker_turn_or_usage():
    assert verify({"status": "missing", "receipt_replay": False}) is None
    fields = identity(_stage(PACKET, {"packet_sha256": digest(PACKET)})).keys()
    evidence = {key: value for key, value in wire_receipt().items() if key in fields or key in {
        "fingerprint", "mode", "hostname", "source_sha256", "started_at", "receipt_replay",
    }}
    result = verify(dict(evidence, status="running", usage=None, usage_status="unknown"))
    assert result.status == "running"
    assert result.native_id is None and result.result is None and result.usage is None
    with pytest.raises(ValueError):
        verify(dict(evidence, status="running", started_at=None))


def test_invalid_unicode_advice_preserves_only_the_independent_usage_measurement():
    evidence = wire_receipt()
    evidence["final_response"] = evidence["turns"][0]["response"] = "\ud800"
    result = verify(json.dumps(evidence, ensure_ascii=True).encode())
    assert result.status == "unknown" and result.result is None
    assert result.usage == {"input_tokens": 11, "output_tokens": 4, "total_tokens": 15}


@pytest.mark.parametrize("key", [b'"status":"completed",', b'"extra":NaN,', b'"extra":1e999,'])
def test_ambiguous_envelope_json_is_refused(key):
    with pytest.raises(ValueError):
        verify(b"{" + key + raw(wire_receipt())[1:])
