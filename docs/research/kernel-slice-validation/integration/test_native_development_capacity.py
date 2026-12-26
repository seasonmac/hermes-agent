from types import SimpleNamespace

import httpx
import pytest

import native_mission_worker as worker
from private_mission import Development


def approved():
    return dict(revision="frozen", decision_id="independent-pass", sources=[], work_item={"task": "demo"})


def test_frozen_development_only_budget_reaches_wire_and_original_input_is_preserved(tmp_path, monkeypatch):
    cfg = {"development_max_output_tokens": 12288}
    run = SimpleNamespace(config=cfg, recovery_routes={})
    seen = []
    route = SimpleNamespace(receipt=lambda p, *, submit: seen.append(p) or {"native_id": "synthetic"})
    claim = SimpleNamespace(attempt_id="dev", mission="sample", binding="owner", payload=approved())
    Development(tmp_path, route, run=run).observe(claim, True)
    payload = seen[0]["payload"]
    assert payload["approved_input"] == approved() and worker.output_cap(payload, True) == 12288
    assert "12288" in payload["response_contract"]
    assert worker.output_cap({"approved_input": approved()}, True) == 5200
    with pytest.raises(ValueError):
        worker.output_cap(payload, False)
    for invalid in (None, False, 0, 16385):
        with pytest.raises(ValueError):
            worker.output_cap(dict(payload, development_max_output_tokens=invalid), True)
    with pytest.raises(ValueError):
        worker.output_cap({"development_max_output_tokens": 12288}, True)

    monkeypatch.setattr(httpx.Client, "_send_single_request", httpx.Client._send_single_request)
    wire = worker.ProviderEvidence(tmp_path, "https://example.test", model="glm-5.2", output_cap=12288)
    wire.start()
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"choices":[]}))) as client:
        body = dict(model="glm-5.2", response_format={"type":"json_object"}, enable_thinking=False)
        with pytest.raises(PermissionError, match="output cap"):
            client.post("https://example.test/chat/completions", json={**body, "max_tokens":12289})
        client.post("https://example.test/chat/completions", json={**body, "max_tokens":12288})
    assert wire.records[0]["output_token_cap"] == 12288
