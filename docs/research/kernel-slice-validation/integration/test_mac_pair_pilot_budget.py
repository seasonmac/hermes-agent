"""Exercise controller reservations and the ordinary model loop's separate limit."""

import json
from pathlib import Path
import socket
import subprocess
import sys

import httpx
import pytest


RELEASE = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"
REPRODUCIBILITY = Path(__file__).resolve().parents[1] / "reproducibility"


@pytest.fixture(scope="module")
def bridge_class(tmp_path_factory):
    output = tmp_path_factory.mktemp("pilot-budget-sealed") / "candidate"
    subprocess.run(
        [sys.executable, "-B", str(REPRODUCIBILITY / "rebuild.py"), "build",
         "--source", str(REPRODUCIBILITY / "releases" / RELEASE[:8]), "--release", RELEASE,
         "--output", str(output)],
        check=True, capture_output=True, text=True,
    )
    with pytest.MonkeyPatch.context() as patches:
        patches.syspath_prepend(str(output / RELEASE))
        from collab_runtime import feishu_bridge

        assert Path(feishu_bridge.__file__).is_relative_to(output / RELEASE)
        return feishu_bridge.Bridge


@pytest.mark.parametrize("slots", [3, 4])
def test_directed_acceptance_needs_two_remaining_reservations(tmp_path, bridge_class, slots):
    lead, peer = "default", "reverse-engineering"
    room, operator = "oc_fixture", "ou_operator"
    nodes = {
        node: {"app_id": f"cli_{node}", "chat_id": room, "token": node * 8,
               "self_ids": [f"ou_{node}"], "peer_mention_id": f"ou_{other}",
               "peer_sender_ids": [f"cli_{other}"], "operator_ids": [operator]}
        for node, other in ((lead, peer), (peer, lead))
    }
    bridge = bridge_class({"database": str(tmp_path / "controller.sqlite"), "nodes": nodes,
                           "lead": lead, "budget": slots, "reserve": 1})
    mission = "pilot-budget-fixture"

    def deliver(node, trigger, text, sender, sender_type):
        decision = bridge.inbound(node, {
            "chat_id": room, "receiving_app_id": f"cli_{node}", "mentions": [f"ou_{node}"],
            "message_id": trigger, "sender_id": sender, "sender_type": sender_type,
            "text": text, "directed_output_safe": True,
        })
        assert decision["action"] == "turn"
        return decision["attempt_id"]

    plan = deliver(lead, "om_root", f"[Mission {mission}] Compare the records.", operator, "user")
    result = bridge.result(lead, {
        "chat_id": room, "trigger_message_id": "om_root", "attempt_id": plan, "kind": "request",
        "body": "Check the second record.", "native_session_id": "lead-session", "native_turn_id": "lead-turn",
    })
    projection = result["projection"]
    assert bridge.project(lead, {"projection_id": projection["projection_id"], "message_id": "om_request",
                                 "chat_id": room}) == {"action": "recorded"}
    acknowledgement = deliver(peer, "om_request", projection["text"], f"cli_{lead}", "app")
    result = bridge.result(peer, {
        "chat_id": room, "trigger_message_id": "om_request", "attempt_id": acknowledgement, "kind": "reply",
        "body": "I will check.", "response_status": "accepted", "native_session_id": "peer-session",
        "native_turn_id": "peer-turn",
    })

    evidence = bridge.evidence(mission)
    assert evidence["ledger"]["budget"] == slots
    assert evidence["ledger"]["used"] == 0 and evidence["ledger"]["reserved"] == 2
    assert [row["state"] for row in evidence["ledger"]["attempts"]] == [
        "completed", "failed" if slots == 3 else "completed",
    ]
    assert (result["projection"] is not None) == (slots == 4)
    rejections = [event["details"] for event in evidence["events"]
                  if event["event"] == "feishu_acceptance_budget_rejected"]
    if slots == 3:
        rejected, = rejections
        assert (rejected["available"], rejected["required"]) == (1, 2)
    else:
        assert not rejections


def test_agent_can_send_summary_after_the_only_main_iteration(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model:\n  context_length: 128000\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    def deny_network(*_args, **_kwargs):
        raise AssertionError("the pilot fixture must not open a socket")

    monkeypatch.setattr(socket, "getaddrinfo", deny_network)
    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_network)

    from run_agent import AIAgent

    requests = []

    def respond(_transport, request):
        if request.method == "GET" and request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "fixture"}]})
        assert request.method == "POST" and str(request.url) == "https://pilot.invalid/v1/chat/completions"
        body = json.loads(request.read())
        requests.append(body)
        summary = len(requests) > 1
        message = {"role": "assistant", "content": "Fixture summary" if summary else None}
        if not summary:
            message["tool_calls"] = [{"id": "todo-1", "type": "function",
                                      "function": {"name": "todo_list", "arguments": "{}"}}]
        reason = "stop" if summary else "tool_calls"
        response = {"id": f"fixture-{len(requests)}", "created": 1, "model": "fixture"}
        if body.get("stream"):
            for index, call in enumerate(message.get("tool_calls", [])):
                call["index"] = index
            events = [
                {**response, "object": "chat.completion.chunk", "choices": [{
                    "index": 0, "delta": delta, "finish_reason": finish_reason,
                }]}
                for delta, finish_reason in ((message, None), ({}, reason))
            ]
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n")
        choice = {"index": 0, "message": message, "finish_reason": reason}
        return httpx.Response(200, json={**response, "object": "chat.completion", "choices": [choice]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    agent = AIAgent(api_key="fixture", base_url="https://pilot.invalid/v1", provider="custom",
                    api_mode="chat_completions", model="fixture", max_iterations=1, max_tokens=64,
                    enabled_toolsets=["todo"], skip_context_files=True, skip_memory=True,
                    skip_background_review=True, quiet_mode=True)
    try:
        result = agent.run_conversation("Review this fixture.")
    finally:
        agent.close()

    main, summary = requests
    assert main["max_tokens"] == summary["max_tokens"] == 64
    assert main["tools"] == summary["tools"]
    assert any(message["role"] == "tool" for message in summary["messages"])
    assert result["api_calls"] == 1
    assert result["final_response"].splitlines()[0] == "Fixture summary"
