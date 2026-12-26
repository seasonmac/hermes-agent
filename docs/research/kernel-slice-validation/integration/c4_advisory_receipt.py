"""Verify a raw receipt returned by the original authenticated C4 worker route.

The caller verifies the authority and obtains the original worker output from
its trusted route. These checks bind the result and accounting to that scope;
they do not create a Gateway receipt or authenticate arbitrary input bytes.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
from math import isfinite

from collab_runtime.store import digest

from c4_advisory_wire import (
    AdvisoryWirePolicy,
    MAX_TOTAL_TOKENS,
    _digest_pin,
    _nonfinite,
    _reasoning_policy,
    _unique,
)
from c4_advisory_worker import _stage
from private_mission_transport import identity


_MAX_RECEIPT_BYTES = 2 * 1024 * 1024
_PROVIDER_COUNTS = ("prompt_tokens", "completion_tokens", "total_tokens")
_RESULT_COUNTS = ("input_tokens", "output_tokens", "total_tokens")
_TOOL_FIELDS = {"tools", "tool_calls", "function_call", "function_calls"}


@dataclass(frozen=True)
class AdvisoryReceiptScope:
    packet_sha256: str
    hostname: str
    worker_sha256: str
    provider: str
    policy: AdvisoryWirePolicy


@dataclass(frozen=True)
class VerifiedAdvisoryReceipt:
    status: str
    native_id: str | None
    session_id: str
    receipt_sha256: str
    result: dict | None = None
    usage: dict[str, int] | None = None
    provider_response_id: str | None = None


def _identifier(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 512
        and value.isprintable()
        and value == value.strip()
    )


def _finite_float(value):
    parsed = float(value)
    if not isfinite(parsed):
        raise ValueError("invalid advisory JSON number")
    return parsed


def _json_object(source):
    try:
        parsed = json.loads(
            source, object_pairs_hook=_unique, parse_constant=_nonfinite,
            parse_float=_finite_float,
        )
    except RecursionError as error:
        raise ValueError("advisory receipt JSON exceeds supported nesting") from error
    if not isinstance(parsed, dict):
        raise ValueError("expected an advisory JSON object")
    return parsed


def _staged(packet, scope):
    if (
        type(scope) is not AdvisoryReceiptScope
        or type(scope.policy) is not AdvisoryWirePolicy
        or not _identifier(scope.hostname)
        or not _identifier(scope.provider)
        or not all(map(_digest_pin, (
            scope.packet_sha256, scope.worker_sha256,
            scope.policy.renderer_sha256, scope.policy.counter_sha256,
        )))
        or not _identifier(scope.policy.model)
        or type(scope.policy.total_tokens) is not int
        or not 0 < scope.policy.total_tokens <= MAX_TOTAL_TOKENS
    ):
        raise ValueError("invalid trusted advisory receipt scope")
    try:
        return _stage(packet, {"packet_sha256": scope.packet_sha256})
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ValueError("original advisory packet differs from receipt scope") from error


def _utc(value):
    if not isinstance(value, str):
        raise ValueError("receipt lacks an original UTC occurrence")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != UTC.utcoffset(None):
        raise ValueError("receipt occurrence is outside UTC")
    return parsed


def _provider_frame(receipt, scope):
    expected = {
        "native_entry": "AIAgent.run_conversation", "model_mode": "live_configured_provider",
        "model": scope.policy.model, "provider": scope.provider,
        "max_turns": 1, "max_reads": 0, "format_repairs": 0, "captures": [],
    }
    return all(
        type(receipt.get(key)) is type(value) and receipt[key] == value
        for key, value in expected.items()
    )


def _native_turn(receipt, expected_native_id):
    rows = receipt.get("turns", [])
    native_id = receipt.get("native_id")
    if native_id is not None and (
        not _identifier(native_id)
        or (expected_native_id is not None and native_id != expected_native_id)
    ):
        raise ValueError("worker native turn differs from the original known identity")
    if (
        not isinstance(rows, list)
        or len(rows) > 1
        or (rows and not isinstance(rows[0], dict))
    ):
        return None, None, False
    turn = rows[0] if rows else None
    if turn is None:
        return None, None, native_id is None
    if turn.get("turn_id") != native_id or receipt.get("native_id_kind") != "turn":
        return None, None, False
    return turn, native_id, True


def _budget_proof(wire, policy, reasoning):
    proof = wire.get("advisory_budget")
    if not isinstance(proof, dict) or proof.keys() != {
        "total_cap", "input_tokens_bound", "completion_cap", "input_sha256",
        "body_sha256", "renderer_sha256", "counter_sha256",
    }:
        return None
    total, inputs, completion = (proof[key] for key in (
        "total_cap", "input_tokens_bound", "completion_cap"
    ))
    recorded = wire.get("reasoning_parameters")
    if (
        any(type(value) is not int or value <= 0 for value in (total, inputs, completion))
        or inputs + completion > total
        or total != policy.total_tokens
        or type(wire.get("output_token_cap")) is not int
        or wire["output_token_cap"] != completion
        or wire.get("request_model") != policy.model
        or wire.get("response_format") != {"type": "json_object"}
        or not isinstance(recorded, dict)
        or recorded.keys() != reasoning.keys()
        or any(type(recorded[key]) is not type(value) or recorded[key] != value
               for key, value in reasoning.items())
        or proof["renderer_sha256"] != policy.renderer_sha256
        or proof["counter_sha256"] != policy.counter_sha256
        or not _digest_pin(proof["input_sha256"])
        or not _digest_pin(proof["body_sha256"])
        or proof["input_sha256"] == proof["body_sha256"]
    ):
        return None
    return inputs, completion


def _occurrence(receipt, wire):
    try:
        ordered = [_utc(receipt["started_at"]), _utc(wire["transport_entered"])]
        for key in ("headers_sent", "body_sent"):
            if key in wire:
                ordered.append(_utc(wire[key]))
        ordered.append(_utc(wire["headers_received"]))
        if "finished_at" in receipt:
            ordered.append(_utc(receipt["finished_at"]))
    except (KeyError, ValueError):
        return False
    return ordered == sorted(ordered)


def _counts(value):
    if not isinstance(value, dict):
        return None
    counts = tuple(value.get(key) for key in _PROVIDER_COUNTS)
    if any(type(count) is not int or count < 0 for count in counts):
        return None
    inputs, outputs, total = counts
    return counts if 0 < total == inputs + outputs else None


def _provider_evidence(receipt, scope, reasoning):
    rows = receipt.get("provider_requests")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    wire = rows[0]
    proof = _budget_proof(wire, scope.policy, reasoning)
    usage = _counts(wire.get("provider_usage"))
    response_id = wire.get("provider_response_id")
    http_status = wire.get("http_status")
    if (
        type(wire.get("round")) is not int
        or wire["round"] != 1
        or type(http_status) is not int
        or not 200 <= http_status < 300
        or not _identifier(response_id)
        or not _occurrence(receipt, wire)
        or proof is None
        or usage is None
    ):
        return None
    return wire, proof, usage, response_id


def _authorized_advice(response, payload):
    try:
        advice = _json_object(response)
    except ValueError:
        return False
    if advice.keys() != {"request_id", "recipient", "reason"}:
        return False
    recipient, reason = advice["recipient"], advice["reason"]
    return (
        advice["request_id"] == payload["request_id"]
        and (recipient is None or isinstance(recipient, str) and recipient in payload["candidate_members"])
        and isinstance(reason, str)
        and 0 < len(reason.strip()) <= 512
    )


def _usage_projection(value, counts):
    return (
        _counts(value) == counts and type(value.get("api_calls")) is int and value["api_calls"] == 1
    )


def _terminal_response(receipt, turn, wire, counts):
    reason = receipt.get("native_exit_reason")
    response = receipt.get("final_response")
    if (
        receipt.get("native_completed") is not True
        or turn.get("native_completed") is not True
        or not isinstance(reason, str)
        or not reason.startswith("text_response(")
        or not reason.endswith(")")
        or turn.get("native_exit_reason") != reason
        or turn.get("format_error")
        or not _TOOL_FIELDS.isdisjoint(turn)
        or not isinstance(response, str)
        or not 0 < len(response.strip()) <= len(response) <= 4096
        or turn.get("response") != response
        or receipt.get("usage_status") != "reported"
        or not _usage_projection(receipt.get("usage"), counts)
        or not _usage_projection(turn.get("usage_cumulative"), counts)
    ):
        return None
    try:
        if _utc(wire["headers_received"]) <= _utc(turn["at"]) <= _utc(receipt["finished_at"]):
            return response
    except (KeyError, ValueError):
        return None
    return None


def _visible_matches(response, wire):
    try:
        encoded = response.strip().encode("utf-8")
    except UnicodeError:
        return False
    visible_bytes = wire.get("visible_bytes")
    return (
        wire["http_status"] == 200
        and wire.get("finish_reason") == "stop"
        and wire.get("tool_calls") is False
        and {"function_call", "function_calls"}.isdisjoint(wire)
        and type(visible_bytes) is int
        and len(encoded) <= visible_bytes <= _MAX_RECEIPT_BYTES
        and wire.get("visible_sha256") == sha256(encoded).hexdigest()
    )


def _completed(receipt, turn, native_id, evidence, payload):
    if (
        receipt["status"] != "completed"
        or native_id is None
        or "finished_at" not in receipt
        or any(receipt.get(key) for key in ("error", "failed", "interrupted", "partial"))
        or not _TOOL_FIELDS.isdisjoint(receipt)
    ):
        return None
    wire, (input_cap, output_cap), counts, _ = evidence
    inputs, outputs, _ = counts
    if inputs > input_cap or outputs > output_cap:
        return None
    response = _terminal_response(receipt, turn, wire, counts)
    if response is None or not _visible_matches(response, wire) or not _authorized_advice(response, payload):
        return None
    return {
        "completed": True, "final_response": response,
        "messages": [{"role": "assistant", "content": response}],
    }


def verify_advisory_receipt(
    raw: bytes, *, original_packet: dict, scope: AdvisoryReceiptScope,
    expected_native_id: str | None = None,
) -> VerifiedAdvisoryReceipt | None:
    """Bind exact original advice and provider accounting without inventing a native turn."""
    staged = _staged(original_packet, scope)
    if expected_native_id is not None and not _identifier(expected_native_id):
        raise ValueError("invalid expected native identity")
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_RECEIPT_BYTES:
        raise ValueError("advisory receipt bytes are unavailable or unbounded")
    receipt = _json_object(raw.decode("utf-8"))
    if receipt == {"status": "missing", "receipt_replay": False} and receipt["receipt_replay"] is False:
        return None
    expected = dict(
        identity(staged), fingerprint=digest([staged, "closed"]), mode="closed",
        hostname=scope.hostname, source_sha256=scope.worker_sha256,
    )
    status = receipt.get("status")
    if (
        any(receipt.get(key) != value for key, value in expected.items())
        or type(receipt.get("receipt_replay")) is not bool
        or not isinstance(status, str)
        or status not in {"completed", "failed", "running", "unknown"}
    ):
        raise ValueError("advisory receipt differs from the original worker identity")
    _utc(receipt.get("started_at"))
    turn, native_id, valid_turn = _native_turn(receipt, expected_native_id)
    frame = valid_turn and _provider_frame(receipt, scope)
    reasoning = _reasoning_policy(scope.policy.reasoning_parameters)
    evidence = _provider_evidence(receipt, scope, reasoning) if frame else None
    initial = valid_turn and not {"model", "provider_requests", "turns", "finished_at"}.intersection(receipt)
    observed = "running" if status == "running" and "finished_at" not in receipt and (initial or frame) else "unknown"
    result = usage = provider_id = None
    if evidence is not None:
        _, _, counts, provider_id = evidence
        usage = dict(zip(_RESULT_COUNTS, counts, strict=True))
        result = _completed(receipt, turn, native_id, evidence, staged["payload"])
        if result is not None:
            observed = "completed"
    return VerifiedAdvisoryReceipt(
        observed, native_id, expected["session_id"], sha256(raw).hexdigest(),
        result, usage, provider_id,
    )
