"""Probe-only Hermes plugin copied into the Gateway's disposable profile."""

from collections import defaultdict
import json
from urllib.request import Request, urlopen


def register(ctx):
    endpoint = ctx.get_config("receipt_endpoint")
    token = ctx.get_config("receipt_token")
    calls = defaultdict(list)

    def observe(tool_name, args, session_id, **identity):
        if tool_name != "collab_reply":
            return {"action": "block", "message": "Only the fixture reply is admitted"}
        if not all(identity.get(key) for key in ("turn_id", "tool_call_id")):
            return {"action": "block", "message": "Missing native call identity"}
        calls[session_id].append((dict(args), identity))
        return None

    def reply(args, session_id, conversation_id, task_id, **kwargs):
        observed = calls[session_id]
        if kwargs.get("turn_origin") or len(observed) != 1:
            return json.dumps({"error": "Unknown or ambiguous reply origin"})
        expected_args, identity = observed.pop()
        if args != expected_args or any(
            identity.get(key) != value
            for key, value in (
                ("conversation_id", conversation_id),
                ("task_id", task_id),
            )
        ):
            return json.dumps({"error": "Tool context changed after authorization"})
        packet = {
            "arguments": args,
            "session_id": session_id,
            "conversation_id": conversation_id,
            "task_id": task_id,
            "turn_id": identity["turn_id"],
            "tool_call_id": identity["tool_call_id"],
        }
        request = Request(
            endpoint,
            data=json.dumps(packet).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=10) as response:
            return response.read().decode()

    properties = {name: {"type": "string"} for name in ("reply_to", "body")}
    ctx.register_tool(
        "collab_reply",
        "mixed_peer_fixture",
        {
            "name": "collab_reply",
            "description": "Record the loopback fixture reply for the original request.",
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
        },
        reply,
    )
    ctx.register_hook("pre_tool_call", observe)
