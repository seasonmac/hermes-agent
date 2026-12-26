"""One frozen collaboration attempt through the installed Hermes and a loopback model."""

import argparse
from contextlib import contextmanager, redirect_stdout
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import re
import runpy
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time


SCRIPT = Path(__file__).resolve()
MODEL = "neutral-loopback"
GOAL = "Exchange one neutral marker with peer. Nonce "


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def intent(role, payload):
    messages = payload["messages"]
    if role == "peer":
        if len(messages) != 1 or messages[0].get("kind") != "request":
            raise ValueError("expected the one original request")
        nonce = messages[0]["body"].removeprefix("REQUEST ")
    else:
        nonce = payload["goal"].removeprefix(GOAL)
    if not re.fullmatch(r"[0-9a-f]{8,64}", nonce):
        raise ValueError("invalid fixture nonce")
    if role == "lead":
        if messages:
            raise ValueError("lead already has a message")
        return {"action": "request", "message_id": "ask-" + nonce, "request_id": "req-" + nonce,
                "recipient": "peer", "body": "REQUEST " + nonce}
    if len(messages) != 1:
        raise ValueError("expected exactly one frozen message")
    message = messages[0]
    if role == "peer":
        expected = {"kind": "request", "message_id": "ask-" + nonce, "request_id": "req-" + nonce,
                    "body": "REQUEST " + nonce, "sender_agent_id": "lead", "recipient_agent_id": "peer"}
        result = {"action": "reply", "message_id": "answer-" + nonce, "reply_to": message["message_id"],
                  "response_status": "answered", "body": "REPLY " + nonce}
    elif role == "resume":
        expected = {"kind": "reply", "message_id": "answer-" + nonce, "request_id": "req-" + nonce,
                    "reply_to": "ask-" + nonce, "response_status": "answered", "body": "REPLY " + nonce,
                    "sender_agent_id": "peer", "recipient_agent_id": "lead"}
        result = {"action": "complete", "reply_id": message["message_id"], "body": "COMPLETE " + nonce}
    else:
        raise ValueError("unknown role")
    if any(message.get(key) != value for key, value in expected.items()):
        raise ValueError("frozen message does not match original request")
    return result


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path == "/api/show":
            # Hermes checks whether a custom endpoint serves Ollama metadata.
            self.send_error(404)
            return
        try:
            if self.path != "/v1/chat/completions":
                raise ValueError("unexpected provider path " + self.path)
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            user = next(m for m in reversed(request["messages"]) if m["role"] == "user")
            content = user["content"]
            if isinstance(content, list):
                content = content[0]["text"]
            payload = json.loads(content)
            if payload != self.server.packet["payload"] or request["model"] != MODEL:
                raise ValueError("provider did not receive the frozen payload and model")
            reply = intent(self.server.packet["role"], payload)
        except (ValueError, KeyError, StopIteration, IndexError, TypeError) as error:
            self.server.failure = str(error)
            self.send_error(400, "invalid fixture input")
            return
        self.server.calls += 1
        message = {"role": "assistant", "content": canonical(reply)}
        if request.get("stream"):
            chunk = {"id": "fixture", "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": message, "finish_reason": "stop"}]}
            data = ("data: " + canonical(chunk) + "\n\ndata: [DONE]\n\n").encode()
            mime = "text/event-stream"
        else:
            reply = {"id": "fixture", "object": "chat.completion",
                     "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}
            data = canonical(reply).encode()
            mime = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def install_runtime(repo, dependencies, scratch):
    sys.path.insert(0, str(repo))
    if dependencies:
        sys.path.insert(1, str(dependencies))
    # Both Hermes versions try the developer checkout's .env at import time.
    # Restrict that documented fallback to the isolated profile in this fixture.
    def audit(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)):
            path = Path(os.fsdecode(args[0]))
            if path.name in {".env", ".op.env"} and not path.resolve().is_relative_to(scratch):
                raise PermissionError("outside fixture profile")
        if event in {"socket.getaddrinfo", "socket.connect"}:
            target = args[0] if event == "socket.getaddrinfo" else args[1]
            if event == "socket.connect" and not isinstance(target, tuple):
                return  # Gateway owner socket inside private profile
            host = target if event == "socket.getaddrinfo" else target[0]
            if host not in {None, "localhost", "127.0.0.1", "::1"}:
                raise PermissionError("fixture permits loopback only")
    sys.addaudithook(audit)
    from hermes_cli import env_loader
    original = env_loader.load_hermes_dotenv

    def isolated_dotenv(*args, **kwargs):
        kwargs["project_env"] = None
        return original(*args, **kwargs)

    env_loader.load_hermes_dotenv = isolated_dotenv


def core_turn(text, url):
    from run_agent import AIAgent
    agent = AIAgent(base_url=url, api_key="fixture", provider="custom", api_mode="chat_completions",
                    model=MODEL, enabled_toolsets=[], quiet_mode=True, max_iterations=1,
                    skip_context_files=True, skip_memory=True, skip_background_review=True)
    try:
        result = agent.run_conversation(user_message=text)
        if result.get("failed") or result.get("interrupted") or result.get("error"):
            raise RuntimeError("AIAgent turn failed")
        turn = result.get("turn_id")
        return {"native_id": turn or agent.session_id, "native_id_kind": "turn" if turn else "single_turn_session",
                "session_id": agent.session_id, "native_entry": "AIAgent.run_conversation",
                "final_response": result["final_response"]}
    finally:
        agent.close()


def control(home, verb, params=None):
    pointer = home / "gateway.sock.path"
    path = pointer.read_text().strip() if pointer.exists() else str(home / "gateway.sock")
    with socket.socket(socket.AF_UNIX) as peer:
        peer.settimeout(2)
        peer.connect(path)
        peer.sendall((canonical({"protocol": 1, "id": 1, "verb": verb, "params": params or {}}) + "\n").encode())
        with peer.makefile("rb") as stream:
            reply = json.loads(stream.readline())
    if not reply.get("ok"):
        raise RuntimeError("isolated Gateway refused " + verb)
    return reply["result"]


def rpc(ws, method, **params):
    ws.send(canonical({"jsonrpc": "2.0", "id": method, "method": method, "params": params}))
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        reply = json.loads(ws.recv(timeout=max(0, deadline - time.monotonic())))
        if reply.get("id") == method:
            if "error" in reply:
                raise RuntimeError(f'{method}: {reply["error"]}')
            return reply["result"]
    raise TimeoutError(method)


def gateway_turn(text, attempt, home, args):
    from websockets.sync.client import connect
    command = [sys.executable, "-I", "-B", str(SCRIPT), "--repo", str(args.repo), "--daemon"]
    if args.dependencies:
        command += ["--dependencies", str(args.dependencies)]
    with (home / "gateway.log").open("wb") as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    descriptor = control(home, "identify")
                except (OSError, ValueError):
                    time.sleep(.1)
                    continue
                if descriptor.get("state") == "ready":
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("isolated Gateway did not reach ready: " + (home / "gateway.log").read_text()[-1500:])
            grant = control(home, "session-ticket", {"profile_id": str(home.resolve()),
                            "instance_id": descriptor["instance_id"], "purpose": "interactive"})
            with connect(descriptor["api_origin"].replace("http:", "ws:", 1) + "/api/ws", proxy=None,
                         subprotocols=["hermes-gateway-v1", "hermes-gateway-ticket." + grant["ticket"]]) as ws:
                created = rpc(ws, "session.create", request_id=attempt, source="tool", model=MODEL,
                              cwd=str(home), toolsets=[])
                sid = created["session_id"]
                admission = rpc(ws, "prompt.submit", session_id=sid, input_id=attempt, text=text)["admission_id"]
                deadline = time.monotonic() + 75
                while time.monotonic() < deadline:
                    receipt = rpc(ws, "prompt.receipt", session_id=sid, admission_id=admission, include_result=True)
                    if receipt["status"] == "terminal":
                        if receipt["outcome"] != "completed":
                            raise RuntimeError("Gateway turn ended with " + receipt["outcome"])
                        return {"native_id": admission, "native_id_kind": "admission", "session_id": sid,
                                "native_entry": "gateway.prompt.receipt", "final_response": receipt["result"]["final_response"]}
                    time.sleep(.1)
                raise TimeoutError("isolated Gateway prompt.receipt")
        finally:
            process.kill()
            process.wait(timeout=10)


def execute(packet, scratch, args):
    home = scratch / "hermes"
    home.mkdir(mode=0o700)
    (scratch / "run").mkdir(mode=0o700)
    os.chdir(scratch)
    env = {key: os.environ[key] for key in ("PATH", "LANG", "TZ", "TMPDIR") if key in os.environ}
    os.environ.clear()
    os.environ.update(env, HOME=str(scratch), USERPROFILE=str(scratch), HERMES_HOME=str(home),
                      HERMES_RUNTIME_DIR=str(scratch / "run"), PYTHONDONTWRITEBYTECODE="1",
                      NO_PROXY="127.0.0.1,localhost", HTTP_PROXY="http://127.0.0.1:1",
                      HTTPS_PROXY="http://127.0.0.1:1", ALL_PROXY="http://127.0.0.1:1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.packet, server.calls, server.failure = packet, 0, None
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1"
            os.environ.update(OPENAI_API_KEY="fixture", OPENAI_BASE_URL=url)
            (home / "config.yaml").write_text(canonical({
                "model": {"provider": "custom", "default": MODEL, "base_url": url},
                "gateway": {"multiplex_profiles": False}, "platform_toolsets": {"cli": []},
                "auxiliary": {"title_generation": {"enabled": False}},
            }))
            (home / "models_dev_cache.json").write_text(canonical({"fixture": {"id": "fixture", "models": {}}}))
            install_runtime(args.repo, args.dependencies, scratch)
            text = canonical(packet["payload"])
            with redirect_stdout(sys.stderr):
                if (args.repo / "gateway/session_controls.py").is_file():
                    result = gateway_turn(text, packet["attempt"], home, args)
                else:
                    result = core_turn(text, url)
            if server.failure or server.calls != 1:
                raise ValueError(f"fixture received {server.calls} matching calls; rejection={server.failure!r}")
            if json.loads(result["final_response"]) != intent(packet["role"], packet["payload"]):
                raise ValueError("native output differed from fixture completion")
            return {**result, "model_mode": "loopback_fixture", "provider_requests": server.calls,
                    "hostname": platform.node(), "system": platform.system(), "machine": platform.machine()}
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def claim(directory, packet, source, query_only):
    if not directory:
        if query_only:
            raise ValueError("lookup requires a receipt directory")
        yield None, None
        return
    stat = directory.stat()
    if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise ValueError("receipt directory must be private and owned by this user")
    path = directory.resolve() / "receipts.sqlite"
    db = (sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
          if query_only else sqlite3.connect(path, isolation_level=None))
    try:
        if not query_only:
            db.execute("CREATE TABLE IF NOT EXISTS receipts(attempt TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT)")
            db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT fingerprint,result FROM receipts WHERE attempt=?", (packet["attempt"],)).fetchone()
        key = digest({"packet": packet, "source": source})
        if row:
            if row[0] != key or row[1] is None:
                raise ValueError("attempt changed or earlier turn has an ambiguous outcome")
            db.commit()
            yield json.loads(row[1]), None
        elif query_only:
            raise ValueError("no terminal receipt for this attempt")
        else:
            db.execute("INSERT INTO receipts VALUES(?,?,NULL)", (packet["attempt"], key))
            db.commit()
            yield None, db
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--dependencies", type=Path)
    parser.add_argument("--receipt-dir", type=Path)
    parser.add_argument("--query-only", action="store_true")
    parser.add_argument("--daemon", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.repo = args.repo.resolve()
    if args.dependencies:
        args.dependencies = args.dependencies.resolve()
    if args.daemon:
        install_runtime(args.repo, args.dependencies, Path(os.environ["HOME"]).resolve())
        sys.argv = ["gateway.run"]
        runpy.run_module("gateway.run", run_name="__main__")
        return
    raw = sys.stdin.buffer.read(65537)
    if len(raw) > 65536:
        raise ValueError("attempt packet too large")
    packet = json.loads(raw)
    if set(packet) != {"role", "attempt", "binding", "payload", "payload_hash"} or digest(packet["payload"]) != packet["payload_hash"]:
        raise ValueError("invalid frozen attempt")
    intent(packet["role"], packet["payload"])
    source = sha256(SCRIPT.read_bytes()).hexdigest()
    with claim(args.receipt_dir, packet, source, args.query_only) as (previous, db):
        if previous is not None:
            print(canonical({**previous, "receipt_replay": True}))
            return
        with TemporaryDirectory(prefix="hn-") as temp:
            observation = execute(packet, Path(temp).resolve(), args)
        receipt = {**{k: packet[k] for k in ("role", "attempt", "binding", "payload_hash")}, **observation,
                   "source_sha256": source, "receipt_replay": False}
        if db is not None:
            db.execute("UPDATE receipts SET result=? WHERE attempt=?", (canonical(receipt), packet["attempt"]))
        print(canonical(receipt))


if __name__ == "__main__":
    main()
