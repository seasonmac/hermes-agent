"""Exercise the dedicated Router boundary with the ordinary worker wire recorder."""

from hashlib import sha256
import json

import httpx
import pytest

from native_mission_worker import ProviderEvidence


ENDPOINT = "https://router.invalid/v1/chat/completions"
MODEL = "glm-5.2"
RENDERER_PIN = "a" * 64
COUNTER_PIN = "b" * 64
PAYLOAD = {
    "model": MODEL,
    "messages": [{"role": "system", "content": "Give one routing recommendation."},
                 {"role": "user", "content": "Choose within this request."}],
    "enable_thinking": False,
    "response_format": {"type": "json_object"},
    "max_completion_tokens": 10,
}


class Counter:
    model = MODEL
    renderer_sha256 = RENDERER_PIN
    counter_sha256 = COUNTER_PIN

    def __init__(self, tokens=7):
        self.tokens = tokens
        self.inputs = []

    def count_upper_bound(self, body):
        self.inputs.append(body)
        return self.tokens


def guarded(tmp_path, monkeypatch, counter):
    from c4_advisory_boundary import guarded_provider_evidence
    from c4_advisory_wire import AdvisoryWirePolicy

    monkeypatch.setattr(httpx.Client, "_send_single_request", httpx.Client._send_single_request)
    policy = AdvisoryWirePolicy(ENDPOINT, MODEL, RENDERER_PIN, COUNTER_PIN, 12,
                                reasoning_parameters=(("enable_thinking", False),))
    evidence = guarded_provider_evidence(ProviderEvidence, policy, counter)(
        tmp_path, "https://router.invalid/v1", model=MODEL, output_cap=10,
    )
    evidence.start()
    return evidence


def test_bound_request_rewrites_only_output_and_persists_budget_before_transport(tmp_path, monkeypatch):
    counter = Counter()
    evidence = guarded(tmp_path, monkeypatch, counter)

    def endpoint(request):
        payload = json.loads(request.content)
        assert len(counter.inputs) == 1
        assert {key: value for key, value in payload.items() if key != "max_completion_tokens"} == json.loads(counter.inputs[0])
        assert payload["max_completion_tokens"] == 5
        assert request.headers["content-length"] == str(len(request.content))
        assert request.headers["authorization"] == "Bearer fixture"
        witness, = json.loads((tmp_path / "provider.json").read_bytes())
        assert witness["advisory_budget"]["body_sha256"] == sha256(request.content).hexdigest()
        assert witness["advisory_budget"]["input_tokens_bound"] == 7
        assert witness["advisory_budget"]["completion_cap"] == 5
        assert witness["transport_entered"]
        return httpx.Response(200, json={"id": "fixture-completion", "choices": [{
            "message": {"content": "{}"}, "finish_reason": "stop",
        }], "usage": {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8}})

    with httpx.Client(transport=httpx.MockTransport(endpoint)) as client:
        assert client.post(ENDPOINT, json=PAYLOAD, headers={"Authorization": "Bearer fixture"}).status_code == 200
        with pytest.raises(PermissionError, match="already attempted"):
            client.post(ENDPOINT, json=PAYLOAD)
    assert evidence.measured() and evidence.records[0]["provider_usage"]["total_tokens"] == 8


@pytest.mark.parametrize("mode", ["path", "verb", "over_budget", "tools"])
def test_unapproved_requests_fail_before_transport_and_cannot_fall_back(tmp_path, monkeypatch, mode):
    counter = Counter(12 if mode == "over_budget" else 7)
    guarded(tmp_path, monkeypatch, counter)

    def disallowed(_):
        pytest.fail("an unapproved request reached a provider transport")

    method = "GET" if mode == "verb" else "POST"
    url = ENDPOINT + "/other" if mode == "path" else ENDPOINT
    body = dict(PAYLOAD, tools=[]) if mode == "tools" else PAYLOAD
    with httpx.Client(transport=httpx.MockTransport(disallowed)) as client:
        with pytest.raises(PermissionError):
            client.request(method, url, json=body)
        with pytest.raises(PermissionError, match="already attempted"):
            client.post(ENDPOINT, json=PAYLOAD)


def test_a_redirect_cannot_create_a_second_wire_operation(tmp_path, monkeypatch):
    guarded(tmp_path, monkeypatch, Counter())
    observed = []

    def route(request):
        observed.append(str(request.url))
        return httpx.Response(307, headers={"Location": ENDPOINT})

    with httpx.Client(transport=httpx.MockTransport(route), follow_redirects=True) as client:
        with pytest.raises(PermissionError, match="already attempted"):
            client.post(ENDPOINT, json=PAYLOAD)
    assert observed == [ENDPOINT]


@pytest.mark.parametrize("mode", ["legacy_function", "input_disagrees", "output_over_cap", "malformed_choice", "malformed_message"])
def test_incompatible_response_keeps_observed_usage_without_returning_advice(tmp_path, monkeypatch, mode):
    evidence = guarded(tmp_path, monkeypatch, Counter())
    message = {"content": "{}"}
    if mode == "legacy_function":
        message["function_call"] = {"name": "unexpected"}
    inputs, outputs = (8, 1) if mode == "input_disagrees" else (7, 6 if mode == "output_over_cap" else 1)

    def route(_):
        choice = {"message": None if mode == "malformed_message" else message, "finish_reason": "stop"}
        return httpx.Response(200, json={"id": "fixture-incompatible", "choices": [
            None if mode == "malformed_choice" else choice,
        ], "usage": {"prompt_tokens": inputs, "completion_tokens": outputs, "total_tokens": inputs + outputs}})

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        with pytest.raises(PermissionError):
            client.post(ENDPOINT, json=PAYLOAD)
    record, = evidence.records
    assert record["provider_usage"]["total_tokens"] == inputs + outputs
    assert record["provider_response_id"] == "fixture-incompatible"
    retained, = json.loads((tmp_path / "provider.json").read_bytes())
    assert retained["provider_usage"] == record["provider_usage"]
    assert retained["provider_response_id"] == "fixture-incompatible"


def test_response_headers_are_durable_when_body_is_interrupted(tmp_path, monkeypatch):
    guarded(tmp_path, monkeypatch, Counter())

    class IncompleteResponse(httpx.SyncByteStream):
        def __iter__(self):
            raise httpx.ReadTimeout("fixture body interrupted")

    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=IncompleteResponse()))) as client:
        with pytest.raises(httpx.ReadTimeout):
            client.post(ENDPOINT, json=PAYLOAD)
        with pytest.raises(PermissionError, match="already attempted"):
            client.post(ENDPOINT, json=PAYLOAD)

    retained, = json.loads((tmp_path / "provider.json").read_bytes())
    assert retained["http_status"] == 200 and retained["headers_received"]
    assert "provider_usage" not in retained
