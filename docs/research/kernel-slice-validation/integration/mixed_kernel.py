"""Drive one Codex → Hermes → Codex peer round-trip using only loopback models."""

import argparse
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import shutil
import sys
from tempfile import TemporaryDirectory
import threading
import time

from codex_kernel import PREFLIGHT, next_event, unpack
from hermes_kernel import connect, rpc


MISSION = "mixed-fixture"
REQUEST_ID = "peer-request"
REQUEST_BODY = "  核对 USD 单位。\nIdentify the original source.\n"
REPLY_BODY = "  原始资料明确标注 USD。\nChecked independently.\n"
PLUGIN = "mixed-peer-fixture"


def last_input(items):
    user = next(item for item in reversed(items) if item.get("role") == "user")
    content = user["content"]
    if isinstance(content, list):
        assert len(content) == 1
        content = content[0]["text"]
    return json.loads(content)


class PeerFixture:
    def __init__(self, ledger):
        self.ledger = ledger
        self.token = secrets.token_hex(32)
        self.hermes_ready = threading.Event()
        self.hermes_session = None
        self.hermes_calls = []
        self.codex_calls = []
        self.failures = []
        self.request = None
        self.reply = None
        self.identities = []

    def codex_model(self, body):
        from fixture_responses import effective_tools

        self.codex_calls.append(body)
        index = len(self.codex_calls)
        user = last_input(body["input"])
        assert "collab_send(args:" in json.dumps(effective_tools(body))
        if index == 1:
            assert user == {"text": "open request", "messages": []}
            args = {"request_id": REQUEST_ID, "target": "hermes", "body": REQUEST_BODY}
            item = {
                "type": "custom_tool_call",
                "call_id": "call_mixed_codex",
                "name": "exec",
                "namespace": "functions",
                "input": "text(await tools.collab_send(" + json.dumps(args) + "));",
            }
        elif index == 2:
            assert user["text"] == "open request"
            assert self.request["receipt"]["message_id"] in json.dumps(body["input"])
            item = codex_text("WAITING_FOR_HERMES")
        else:
            assert index == 3
            assert user == {
                "text": "read authenticated reply",
                "messages": [self.reply["message"]],
            }
            item = codex_text("MIXED_FIXTURE_COMPLETE")
        return sse(
            [
                {
                    "type": "response.created",
                    "response": {"id": f"codex_fixture_{index}"},
                },
                {"type": "response.output_item.done", "item": item},
                {
                    "type": "response.completed",
                    "response": {
                        "id": f"codex_fixture_{index}",
                        "usage": {
                            "input_tokens": 11,
                            "input_tokens_details": {"cached_tokens": 0},
                            "output_tokens": 2,
                            "output_tokens_details": {"reasoning_tokens": 0},
                            "total_tokens": 13,
                        },
                    },
                },
            ]
        )

    def hermes_model(self, body):
        self.hermes_calls.append(body)
        index = len(self.hermes_calls)
        assert {tool["function"]["name"] for tool in body["tools"]} == {"collab_reply"}
        assert last_input(body["messages"]) == {
            "text": "review the original",
            "messages": [self.request["message"]],
        }
        if index == 1:
            args = {
                "reply_to": self.request["message"]["message_id"],
                "body": REPLY_BODY,
            }
            delta = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_mixed_hermes",
                        "type": "function",
                        "function": {
                            "name": "collab_reply",
                            "arguments": json.dumps(args),
                        },
                    }
                ],
            }
            terminal = "tool_calls"
        else:
            assert index == 2
            assert self.reply["receipt"]["message_id"] in json.dumps(body["messages"])
            delta = {"role": "assistant", "content": "HERMES_REPLIED"}
            terminal = "stop"
        if body.get("stream"):
            return sse(
                [
                    {
                        "id": "hermes_fixture",
                        "choices": [
                            {"index": 0, "delta": delta, "finish_reason": terminal}
                        ],
                    }
                ],
                finish=True,
            )
        delta.get("tool_calls", [{}])[0].pop("index", None)
        return "application/json", json.dumps(
            {
                "id": "hermes_fixture",
                "choices": [{"index": 0, "message": delta, "finish_reason": terminal}],
            }
        ).encode()

    def hermes_reply(self, packet):
        from collab_runtime.kernel import Kernel

        assert self.hermes_ready.wait(8), "Hermes native admission was not recorded"
        assert packet["session_id"] == packet["conversation_id"] == self.hermes_session
        assert (
            packet["task_id"]
            and packet["turn_id"]
            and packet["tool_call_id"] == "call_mixed_hermes"
        )
        assert packet["arguments"] == {
            "reply_to": self.request["message"]["message_id"],
            "body": REPLY_BODY,
        }
        kernel = Kernel(self.ledger)
        attempt = kernel.attempt("hermes-reply")
        assert (
            attempt.binding == "H" and attempt.state == "running" and attempt.native_id
        )
        receipt = kernel.reply(
            "hermes-reply",
            "hermes:" + packet["tool_call_id"],
            packet["arguments"]["reply_to"],
            "answered",
            packet["arguments"]["body"],
        )
        self.identities.append(
            {
                key: packet[key]
                for key in (
                    "session_id",
                    "conversation_id",
                    "task_id",
                    "turn_id",
                    "tool_call_id",
                )
            }
        )
        self.reply = kernel.messages(MISSION)[-1]
        return "application/json", json.dumps(receipt).encode()


def codex_text(text):
    return {
        "type": "message",
        "id": "msg_" + text.lower(),
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }


def sse(events, *, finish=False):
    payload = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    if finish:
        payload += "data: [DONE]\n\n"
    return "text/event-stream", payload.encode()


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def do_POST(self):
        fixture = self.server.fixture
        if self.path == "/api/show":
            # Hermes probes custom providers for Ollama support. This fixture serves OpenAI APIs.
            self.send_error(404)
            return
        try:
            if (
                self.path == "/fixture/tool-reply"
                and self.headers.get("Authorization") != f"Bearer {fixture.token}"
            ):
                self.send_error(403)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/v1/responses":
                assert not self.headers.get("Authorization")
                kind, payload = fixture.codex_model(body)
            elif self.path == "/v1/chat/completions":
                assert (
                    self.headers.get("Authorization")
                    == "Bearer synthetic-loopback-only"
                )
                kind, payload = fixture.hermes_model(body)
            elif self.path == "/fixture/tool-reply":
                kind, payload = fixture.hermes_reply(body)
            else:
                raise AssertionError(f"Unexpected fixture endpoint {self.path}")
        except (AssertionError, KeyError, TypeError, ValueError) as exc:
            fixture.failures.append(f"{self.path}: {exc!r}")
            self.send_error(400, "fixture contract rejected")
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@contextmanager
def serve(fixture):
    with ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler) as server:
        server.fixture = fixture
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join(timeout=5)


def prepare_hermes(repo, root, fixture, port):
    from tests.gateway.fixtures.local_recovery_probe import child_env

    home, user, runtime, bundled = (
        root / name for name in ("hermes", "hermes-user", "run", "bundled")
    )
    for path in (home, user, runtime, bundled):
        path.mkdir(mode=0o700)
    plugin = home / "plugins" / PLUGIN
    plugin.mkdir(parents=True)
    shutil.copyfile(
        Path(__file__).with_name("mixed_hermes_plugin.py"), plugin / "__init__.py"
    )
    (plugin / "plugin.yaml").write_text(
        json.dumps(
            {
                "name": PLUGIN,
                "version": "0.0.1",
                "description": "Loopback peer fixture",
                "provides_tools": ["collab_reply"],
                "provides_hooks": ["pre_tool_call"],
            }
        )
    )
    origin = f"http://127.0.0.1:{port}"
    (home / "config.yaml").write_text(
        json.dumps(
            {
                "gateway": {"multiplex_profiles": False},
                "model": {
                    "provider": "custom",
                    "default": "mixed-fixture",
                    "base_url": origin + "/v1",
                },
                "auxiliary": {"title_generation": {"enabled": False}},
                "platform_toolsets": {"cli": ["mixed_peer_fixture"]},
                "mcp_servers": {},
                "tools": {"tool_search": {"enabled": "off"}},
                "plugins": {
                    "enabled": [PLUGIN],
                    "entries": {
                        PLUGIN: {
                            "settings": {
                                "receipt_endpoint": origin + "/fixture/tool-reply",
                                "receipt_token": fixture.token,
                            }
                        }
                    },
                },
            }
        )
    )
    environment = {
        **child_env(),
        "HOME": str(user),
        "USERPROFILE": str(user),
        "HERMES_HOME": str(home),
        "HERMES_RUNTIME_DIR": str(runtime),
        "HERMES_BUNDLED_PLUGINS": str(bundled),
        "PYTHONPATH": str(repo),
        "PYTHONDONTWRITEBYTECODE": "1",
        "OPENAI_API_KEY": "synthetic-loopback-only",
        "OPENAI_BASE_URL": origin + "/v1",
        **loopback_proxy(),
    }
    return home, environment


def loopback_proxy():
    return {
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        **{
            key: "http://127.0.0.1:1"
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
        },
    }


def prepare_codex(binary, root, port):
    from probe_codex import CONFIG, Client

    state, work, user = (root / name for name in ("codex", "work", "codex-user"))
    for path in (state, work, user):
        path.mkdir(mode=0o700)
    (state / "config.toml").write_text(CONFIG.format(port=port))
    env = {
        "HOME": str(user),
        "PATH": "/usr/bin:/bin",
        "CODEX_HOME": str(state),
        "TMPDIR": str(root),
        **loopback_proxy(),
    }
    return Client(binary, env, work, True), work


def await_hermes(kernel, adapter, attempt_id):
    from collab_runtime.runner import reconcile

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        state = reconcile(kernel, MISSION, adapter).get(attempt_id)
        if state == "completed":
            return
        assert state not in {"failed", "cancelled"}, state
        time.sleep(0.05)
    raise TimeoutError("Hermes terminal receipt did not arrive")


def next_codex_terminal(client, pointer, turn):
    def match(event):
        return (
            event.get("method") == "turn/completed"
            and event["params"]["turn"]["id"] == turn
        )

    pointer, event = next_event(client, pointer, match)
    assert event["params"]["turn"]["status"] == "completed", event
    return pointer


def codex_request(kernel, codex, client, thread, fixture):
    from collab_runtime.runner import dispatch

    kernel.admit(
        MISSION, "lead", "codex-send", "C", {"text": "open request"}, reserve=20
    )
    assert dispatch(kernel, "codex-send", codex) == "running"
    original = kernel.attempt("codex-send")
    pointer, call = next_event(
        client, 0, lambda event: event.get("method") == "item/tool/call"
    )
    receipt = record_codex_request(kernel, fixture, thread, call["params"])
    client.send(
        {
            "id": call["id"],
            "result": {
                "success": True,
                "contentItems": [{"type": "inputText", "text": json.dumps(receipt)}],
            },
        }
    )
    pointer = next_codex_terminal(client, pointer, original.native_id)
    observed = codex.query(original)
    assert observed.status == "completed"
    kernel.finish(
        "codex-send", observed.native_id, "completed", wait_for=receipt["in_reply_to"]
    )
    assert kernel.step_state(MISSION, "lead") == "waiting_event"
    return pointer, receipt["recipient_step"]["step_id"]


def record_codex_request(kernel, fixture, thread, params):
    original = kernel.attempt("codex-send")
    assert (
        params["threadId"] == thread
        and params["turnId"] == original.native_id
        and isinstance(params["callId"], str)
        and params["callId"]
    ), "unexpected Codex callback identity"
    assert params["tool"] == "collab_send"
    args = params["arguments"]
    assert args == {"request_id": REQUEST_ID, "target": "hermes", "body": REQUEST_BODY}
    receipt = kernel.request(
        "codex-send",
        "codex:" + params["callId"],
        args["request_id"],
        args["target"],
        args["body"],
    )
    fixture.request = kernel.messages(MISSION)[0]
    return receipt


def roundtrip(kernel, fixture, client, work, home, descriptor):
    from fixture_responses import TOOL
    from collab_runtime.native import CodexAdapter, HermesAdapter
    from collab_runtime.runner import dispatch, reconcile

    thread = unpack(
        client,
        "thread/start",
        {
            "cwd": str(work),
            "model": "gpt-6.1-sol",
            "modelProvider": "preflight_fixture",
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "baseInstructions": "Synthetic local fixture only.",
            "dynamicTools": [TOOL],
        },
    )["thread"]["id"]
    codex = CodexAdapter(partial(unpack, client), {"C": thread})
    pointer, peer = codex_request(kernel, codex, client, thread, fixture)
    with connect(home, descriptor) as socket:
        call = partial(rpc, socket)
        session = call(
            "session.create",
            {
                "request_id": "mixed-session",
                "source": "tool",
                "model": "mixed-fixture",
                "cwd": str(home),
                "toolsets": ["mixed_peer_fixture"],
            },
        )["session_id"]
        fixture.hermes_session = session
        hermes = HermesAdapter(call, {"H": session})
        kernel.admit(
            MISSION,
            peer,
            "hermes-reply",
            "H",
            {"text": "review the original"},
            reserve=20,
        )
        assert dispatch(kernel, "hermes-reply", hermes) == "running"
        fixture.hermes_ready.set()
        await_hermes(kernel, hermes, "hermes-reply")
    assert kernel.step_state(MISSION, "lead") == "ready"
    assert kernel.step_state(MISSION, peer) == "result_pending"
    kernel.admit(
        MISSION,
        "lead",
        "codex-follow-up",
        "C",
        {"text": "read authenticated reply"},
        reserve=20,
    )
    assert dispatch(kernel, "codex-follow-up", codex) == "running"
    next_codex_terminal(client, pointer, kernel.attempt("codex-follow-up").native_id)
    assert reconcile(kernel, MISSION, codex) == {"codex-follow-up": "completed"}
    request, reply = validate_messages(kernel)
    assert len(fixture.codex_calls) == 3
    assert len(fixture.hermes_calls) == 2
    assert len(fixture.identities) == 1
    return {
        "scope": "one disposable ledger; real local Hermes Gateway and Codex AppServer; loopback model fixtures",
        "real_model_calls": 0,
        "codex_provider_requests": len(fixture.codex_calls),
        "hermes_provider_requests": len(fixture.hermes_calls),
        "durable_business_messages": len((request, reply)),
        "exact_body_and_reverse_step_references": True,
        "original_reply_to": True,
        "codex_callback_thread_turn_call_bound": True,
        "hermes_callback_session_hook_bound": True,
        "codex_original_wait_resumed": True,
        "reserved_fixture_units": kernel.status(MISSION)["reserved"],
    }


def validate_messages(kernel):
    request, reply = (row["message"] for row in kernel.messages(MISSION))
    assert (request["body"], reply["body"]) == (REQUEST_BODY, REPLY_BODY)
    assert (
        reply["reply_to"] == request["message_id"]
        and reply["request_id"] == request["request_id"]
    )
    assert (
        reply["sender_step"] == request["recipient_step"]
        and reply["recipient_step"] == request["sender_step"]
    )
    return request, reply


def prepare_ledger(ledger):
    from collab_runtime.kernel import Kernel

    kernel = Kernel(ledger)
    kernel.bootstrap(MISSION, "peer-review", ("codex", "hermes"), 60)
    kernel.add_step(MISSION, "lead", "codex")
    kernel.bind(MISSION, "C", "codex", "codex", "local")
    kernel.bind(MISSION, "H", "hermes", "hermes", "local")
    return kernel, PeerFixture(ledger)


def exercise_ledger_only(ledger):
    kernel, fixture = prepare_ledger(ledger)
    kernel.admit(
        MISSION, "lead", "codex-send", "C", {"text": "open request"}, reserve=20
    )
    kernel.claim("codex-send")
    kernel.accept("codex-send", "codex-test-turn")
    call = {
        "threadId": "codex-test-thread",
        "turnId": "codex-test-turn",
        "callId": "call_mixed_codex",
        "tool": "collab_send",
        "arguments": {
            "request_id": REQUEST_ID,
            "target": "hermes",
            "body": REQUEST_BODY,
        },
    }
    try:
        record_codex_request(
            kernel, fixture, call["threadId"], {**call, "turnId": "other-turn"}
        )
    except AssertionError as error:
        assert str(error) == "unexpected Codex callback identity"
    else:
        raise AssertionError("foreign Codex turn accepted")
    assert kernel.messages(MISSION) == []
    receipt = record_codex_request(kernel, fixture, call["threadId"], call)
    kernel.finish(
        "codex-send", call["turnId"], "completed", wait_for=receipt["in_reply_to"]
    )
    assert kernel.step_state(MISSION, "lead") == "waiting_event"

    peer = receipt["recipient_step"]["step_id"]
    admitted = kernel.admit(
        MISSION, peer, "hermes-reply", "H", {"text": "review the original"}, reserve=20
    )
    assert admitted.payload["messages"] == [fixture.request["message"]]
    kernel.claim("hermes-reply")
    kernel.accept("hermes-reply", "hermes-test-admission")
    fixture.hermes_session = "hermes-test-session"
    fixture.hermes_ready.set()
    packet = {
        "session_id": fixture.hermes_session,
        "conversation_id": fixture.hermes_session,
        "task_id": "hermes-test-task",
        "turn_id": "hermes-test-turn",
        "tool_call_id": "call_mixed_hermes",
        "arguments": {"reply_to": receipt["in_reply_to"], "body": REPLY_BODY},
    }
    try:
        fixture.hermes_reply({**packet, "session_id": "other-session"})
    except AssertionError:
        assert len(kernel.messages(MISSION)) == 1
    else:
        raise AssertionError("foreign Hermes session accepted")
    fixture.hermes_reply(packet)
    kernel.finish("hermes-reply", "hermes-test-admission", "completed", result={})
    assert kernel.step_state(MISSION, "lead") == "ready"
    kernel = type(kernel)(ledger)
    request, reply = validate_messages(kernel)
    followup = kernel.admit(
        MISSION,
        "lead",
        "codex-follow-up",
        "C",
        {"text": "read authenticated reply"},
        reserve=20,
    )
    assert followup.payload["messages"] == [reply]
    return {
        "scope": "one disposable ledger with synthetic callback context; native subprocesses not exercised",
        "durable_business_messages": len((request, reply)),
        "exact_body_and_reverse_step_references": True,
        "foreign_codex_turn_and_hermes_session_rejected": True,
        "codex_original_wait_resumed": True,
    }


def exercise(repo, binary):
    from tests.gateway.fixtures.local_recovery_probe import daemon

    with TemporaryDirectory(prefix="mk-") as temporary:
        root = Path(temporary)
        kernel, fixture = prepare_ledger(root / "runtime.sqlite")
        with serve(fixture) as port:
            home, environment = prepare_hermes(repo, root, fixture, port)
            client, work = prepare_codex(binary, root, port)
            try:
                with daemon(repo, home, environment, barrier=False) as (_, descriptor):
                    result = roundtrip(kernel, fixture, client, work, home, descriptor)
            except (AssertionError, RuntimeError, TimeoutError):
                print(json.dumps(fixture.failures), file=sys.stderr)
                log = home / "restart.log"
                if log.is_file():
                    print(log.read_text()[-4500:], file=sys.stderr)
                raise
            finally:
                close = client.close()
            assert close == {"exit_code": 0, "forced": False}, close
            assert not fixture.failures, fixture.failures
            return {**result, "codex_owner_exit": close}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--binary", help="Codex binary for the native two-process run")
    mode.add_argument(
        "--ledger-only",
        action="store_true",
        help="Exercise ledger transitions and callback guards without subprocesses or sockets",
    )
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[4]
    sys.path[:0] = [str(PREFLIGHT), str(repo), str(args.runtime.resolve() / "src")]
    if args.ledger_only:
        with TemporaryDirectory(prefix="mk-ledger-") as temporary:
            result = exercise_ledger_only(Path(temporary) / "runtime.sqlite")
    else:
        result = exercise(repo, args.binary)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
