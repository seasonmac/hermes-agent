"""Exercise the sealed closed worker's real Hermes Chat Completions request."""

from hashlib import sha256
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace

import httpx

import native_mission_worker as worker
from c4_advisory_boundary import guarded_provider_evidence
from c4_advisory_wire import AdvisoryWirePolicy
from c4_advisory_worker import _pin_native_agent


BASE_URL = "https://router.invalid/v1"
MODEL = "glm-5.2"


class FixtureCounter:
    model = MODEL
    renderer_sha256 = "c" * 64
    counter_sha256 = "d" * 64

    def count_upper_bound(self, raw):
        body = json.loads(raw)
        assert set(body) == {"model", "messages", "response_format", "enable_thinking", "n", "stream"}
        assert [message["role"] for message in body["messages"]] == ["system", "user"]
        return 21


def test_closed_hermes_worker_sends_one_bounded_advisory_request(tmp_path, monkeypatch):
    repo = Path(__file__).resolve().parents[4]
    attempt = tmp_path / "attempt"
    home = attempt / "profile" / "hermes"
    home.mkdir(parents=True, mode=0o700)
    runtime = home.with_name("runtime")
    runtime.mkdir(mode=0o700)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(home.parent))
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(sys, "path", list(sys.path))
    # The sealed worker installs a process-lifetime profile hook. This fixture owns its environment
    # and blocks sockets below, so it need not leave the hook attached after the test.
    monkeypatch.setattr(worker, "sys", SimpleNamespace(path=sys.path, addaudithook=lambda _: None))

    network_attempts = []

    def deny_network(*args, **kwargs):
        network_attempts.append(True)
        raise PermissionError("network disabled in closed-worker fixture")

    monkeypatch.setattr(socket, "getaddrinfo", deny_network)
    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_network)

    import run_agent
    from hermes_cli import env_loader

    monkeypatch.setattr(run_agent, "AIAgent", run_agent.AIAgent)
    monkeypatch.setattr(env_loader, "load_hermes_dotenv", env_loader.load_hermes_dotenv)
    _pin_native_agent(str(repo))

    counter = FixtureCounter()
    policy = AdvisoryWirePolicy(
        BASE_URL + "/chat/completions", MODEL, counter.renderer_sha256, counter.counter_sha256, 33,
        completion_field="max_tokens", reasoning_parameters=(("enable_thinking", False),),
    )
    config = {"model": MODEL, "provider": "custom", "api_mode": "chat_completions",
              "base_url": BASE_URL, "api_key": "fixture-placeholder"}
    monkeypatch.setattr(worker, "profile_model", lambda *_: dict(config))
    monkeypatch.setattr(worker, "restrict_to_provider", lambda _: None)
    monkeypatch.setattr(worker, "output_cap", lambda *_: min(worker.DEFAULT_OUTPUT_CAP, policy.total_tokens))
    monkeypatch.setattr(httpx.Client, "_send_single_request", httpx.Client._send_single_request)
    monkeypatch.setattr(worker, "ProviderEvidence", guarded_provider_evidence(worker.ProviderEvidence, policy, counter))

    answer = json.dumps({"request_id": "fixture-request", "recipient": "peer", "reason": "The policy names peer."})
    provider_calls = []

    def fixture_transport(_client, request):
        assert request.method == "POST" and str(request.url) == policy.endpoint
        raw = request.read()
        provider_calls.append(raw)
        body = json.loads(raw)
        assert body["max_tokens"] == 12 and body["enable_thinking"] is False
        assert body["n"] == 1 and body["stream"] is False
        return httpx.Response(200, json={
            "id": "fixture-response", "object": "chat.completion", "created": 1, "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": answer}}],
            "usage": {"prompt_tokens": 19, "completion_tokens": 3, "total_tokens": 22},
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fixture_transport)
    args = SimpleNamespace(repo=repo, dependencies=None, profile=home, closed=True)
    packet = {"payload": {
        "action": "suggest_request_recipient", "request_id": "fixture-request",
        "candidate_members": ["peer"], "body": "Select one candidate.", "messages": [],
        "worker_limits": {"max_turns": 1, "max_reads": 0, "final_shapes": [["request_id", "recipient", "reason"]]},
    }}
    snapshot = {"session_id": "isolated-advisory-wire"}
    worker.run_model(args, attempt, packet, snapshot)

    assert snapshot["status"] == "completed" and snapshot["final_response"] == answer
    assert snapshot["native_entry"] == "AIAgent.run_conversation"
    assert not network_attempts
    sent, = provider_calls
    receipt, = json.loads((attempt / "provider.json").read_bytes())
    assert receipt["advisory_budget"]["body_sha256"] == sha256(sent).hexdigest()
    assert receipt["provider_usage"]["total_tokens"] == 22
