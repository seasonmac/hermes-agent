"""Prepare one exact advisory provider request without accessing a provider.

The controller supplies policy and the offline counter from its trusted
configuration. No live C4 provider route is provisioned by this module.
"""

from dataclasses import dataclass
from hashlib import sha256
from ipaddress import IPv6Address
import json
import re
from typing import Protocol
from urllib.parse import urlsplit


MAX_WIRE_BYTES = 64 * 1024
MAX_TOTAL_TOKENS = (1 << 63) - 1
_CAP_FIELDS = {"max_completion_tokens", "max_tokens"}
_BODY_FIELDS = {"model", "messages", "stream", "n", "response_format"}
_ROLES = (["user"], ["system", "user"])


@dataclass(frozen=True)
class AdvisoryWirePolicy:
    endpoint: str
    model: str
    renderer_sha256: str
    counter_sha256: str
    total_tokens: int
    completion_field: str = "max_completion_tokens"
    reasoning_parameters: tuple[tuple[str, bool | str], ...] = ()


class AdvisoryInputCounter(Protocol):
    """Trusted, network-free count including the pinned renderer's full input overhead.

    The independently configured provider contract must guarantee the output
    cap field leaves rendered input unchanged and bounds all generation tokens.
    """

    model: str
    renderer_sha256: str
    counter_sha256: str

    def count_upper_bound(self, input_body: bytes) -> int: ...


@dataclass(frozen=True)
class PreparedAdvisoryRequest:
    """Send these exact bytes to this endpoint once, without redirects or retry."""

    endpoint: str
    body: bytes
    input_sha256: str
    input_tokens_bound: int
    completion_cap: int


def _validate_endpoint(endpoint):
    if (
        not isinstance(endpoint, str)
        or not endpoint.startswith("https://")
        or not endpoint.isascii()
        or not endpoint.isprintable()
        or any(c in endpoint for c in (" ", "?", "#"))
    ):
        raise ValueError("invalid advisory HTTPS endpoint")
    parsed = urlsplit(endpoint)
    host = parsed.hostname
    port = parsed.port
    if not host or port == 0:
        raise ValueError("invalid advisory HTTPS origin")
    if ":" in host:
        if "%" in host:
            raise ValueError("invalid advisory HTTPS origin")
        host = f"[{IPv6Address(host).compressed}]"
    elif not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                 for label in host.split(".")):
        raise ValueError("invalid advisory HTTPS origin")
    authority = host if port is None else f"{host}:{port}"
    if (
        parsed.netloc != authority
        or not parsed.path.endswith("/chat/completions")
        or not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)+", parsed.path)
        or any(segment in (".", "..") for segment in parsed.path.split("/"))
    ):
        raise ValueError("invalid advisory completion endpoint")


def _digest_pin(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _reasoning_policy(pairs):
    if type(pairs) is tuple:
        if not pairs:
            return {}
        if len(pairs) == 1 and type(pairs[0]) is tuple and len(pairs[0]) == 2:
            key, value = pairs[0]
            if type(key) is str and (
                (key == "enable_thinking" and value is False)
                or (key == "reasoning_effort" and type(value) is str and value == "low")
            ):
                return {key: value}
    raise ValueError("unsupported advisory reasoning policy")


def _check_policy(policy, endpoint, counter):
    if type(policy) is not AdvisoryWirePolicy:
        raise ValueError("expected an authorized advisory wire policy")
    _validate_endpoint(endpoint)
    if endpoint != policy.endpoint:
        raise ValueError("provider origin or path differs from advisory authorization")
    if (
        not isinstance(policy.model, str)
        or not policy.model
        or not policy.model.isprintable()
        or policy.model != policy.model.strip()
        or not _digest_pin(policy.renderer_sha256)
        or not _digest_pin(policy.counter_sha256)
        or type(policy.total_tokens) is not int
        or not 0 < policy.total_tokens <= MAX_TOTAL_TOKENS
        or not isinstance(policy.completion_field, str)
        or policy.completion_field not in _CAP_FIELDS
    ):
        raise ValueError("invalid advisory model, counter or token policy")
    if (
        getattr(counter, "model", None) != policy.model
        or getattr(counter, "renderer_sha256", None) != policy.renderer_sha256
        or getattr(counter, "counter_sha256", None) != policy.counter_sha256
        or not callable(getattr(counter, "count_upper_bound", None))
    ):
        raise ValueError("advisory input counter differs from authorization")
    return _reasoning_policy(policy.reasoning_parameters)


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate advisory JSON member")
    return fields


def _nonfinite(_):
    raise ValueError("invalid advisory JSON constant")


def _encode(body):
    return json.dumps(
        body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _check_messages(messages):
    if not isinstance(messages, list) or not 1 <= len(messages) <= 2:
        raise ValueError("expected one advisory user message with optional system text")
    for message in messages:
        if (
            not isinstance(message, dict)
            or set(message) != {"role", "content"}
            or not isinstance(message["content"], str)
            or not message["content"].strip()
        ):
            raise ValueError("advisory messages require plain text")
    if [message["role"] for message in messages] not in _ROLES:
        raise ValueError("invalid advisory message roles")


def _input_body(raw, policy, reasoning):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_WIRE_BYTES:
        raise ValueError("expected a bounded UTF-8 JSON advisory body")
    try:
        body = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_nonfinite
        )
    except RecursionError as error:
        raise ValueError("advisory body exceeds supported JSON nesting") from error
    if (
        not isinstance(body, dict)
        or body.keys() - (_BODY_FIELDS | {policy.completion_field} | reasoning.keys())
        or body.get("model") != policy.model
    ):
        raise ValueError("advisory body differs from its authorized model or field set")
    for key, value in reasoning.items():
        observed = body.get(key)
        if type(observed) is not type(value) or observed != value:
            raise ValueError("advisory reasoning differs from authorization")
    _check_messages(body.get("messages"))
    n = body.get("n", 1)
    if type(n) is not int or n != 1 or body.get("stream", False) is not False:
        raise ValueError("advisory requires one nonstreaming completion")
    response_format = {"type": "json_object"}
    if body.get("response_format", response_format) != response_format:
        raise ValueError("unsupported advisory response format")
    requested = body.pop(policy.completion_field, policy.total_tokens)
    if type(requested) is not int or requested <= 0:
        raise ValueError("invalid advisory completion token cap")
    body.update(n=1, stream=False, response_format=response_format)
    return body, requested


def prepare_advisory_request(
    raw_body: bytes, *, endpoint: str, policy: AdvisoryWirePolicy, counter: AdvisoryInputCounter
) -> PreparedAdvisoryRequest:
    """Validate the exact provider input and allocate only its remaining token budget."""
    reasoning = _check_policy(policy, endpoint, counter)
    body, requested = _input_body(raw_body, policy, reasoning)
    model_input = _encode(body)
    input_bound = counter.count_upper_bound(model_input)
    if type(input_bound) is not int or not 0 < input_bound < policy.total_tokens:
        raise ValueError("advisory input bound leaves no provable completion budget")
    cap = min(requested, policy.total_tokens - input_bound)
    body[policy.completion_field] = cap
    return PreparedAdvisoryRequest(
        endpoint, _encode(body), sha256(model_input).hexdigest(), input_bound, cap
    )
