"""Keep local C4 execution on the original sealed worker and request journal."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess
import sys

import pytest


HERE = Path(__file__).resolve().parent
WORKER = HERE / "native_mission_worker.py"
WORKER_PIN = "80943596402b721aaa33a8e1366440ea5d8600b9778605f0ffbf3f033ae48d36"
ENDPOINT = "https://advisory.invalid/v1/chat/completions"


def raw(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def pin(value):
    return sha256(raw(value)).hexdigest()


def put(path, data):
    path.write_bytes(data)
    path.chmod(0o600)
    return file_ref(path)


def file_ref(path):
    return {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def configured(tmp_path, request):
    root = tmp_path.resolve()
    repo = root / "repo"
    profile = root / "profile"
    state = root / "c4-state"
    for directory in (repo, profile, state):
        directory.mkdir(mode=0o700)
    cli = repo / "hermes_cli"
    cli.mkdir()
    (cli / "__init__.py").touch()
    (cli / "env_loader.py").write_text("def load_hermes_dotenv(*args, **kwargs):\n    pass\n")
    usage = getattr(request, "param", None) or {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}
    (repo / "run_agent.py").write_text(
        f"FIXTURE_USAGE = {usage!r}\n" + '''import json
import sys
from pathlib import Path
import httpx

class AIAgent:
    def __init__(self, session_id, **options):
        for event, args in (
            ("socket.getaddrinfo", ("advisory.invalid", 443, 0, 0, 0)),
            ("subprocess.Popen", ("never-executed", [], None, {})),
        ):
            try:
                sys.audit(event, *args)
            except PermissionError:
                pass
            else:
                raise RuntimeError("pre-provider audit gate missing")
        self.session_id = session_id
        self.tools = []
        self.valid_tool_names = set()
        assert options["enabled_toolsets"] == []
        assert options["reasoning_config"] == {}
        self._auto_recovery_cycles = 3
        self.endpoint = options["base_url"] + "/chat/completions"
        self.reasoning = options["request_overrides"]["extra_body"]

    def run_conversation(self, user_message, system_message, conversation_history):
        assert not conversation_history
        assert self._auto_recovery_cycles == 0
        answer = '{"request_id":"fixture-request","recipient":"peer","reason":"role fit"}'
        def provider(request):
            data = json.loads(request.content)
            assert data["max_tokens"] == 8
            with (Path.cwd().parent / "fixture-provider-count").open("ab") as log:
                log.write(b"sent\\n")
            return httpx.Response(200, json={"id":"fixture-wire-reply", "choices":[{"message":{"content":answer},"finish_reason":"stop"}],
                                            "usage":FIXTURE_USAGE})
        request = {"model":"glm-5.2","messages":[{"role":"system","content":system_message},{"role":"user","content":user_message}],
                   "stream":False,"max_tokens":12,"response_format":{"type":"json_object"},**self.reasoning}
        with httpx.Client(transport=httpx.MockTransport(provider), trust_env=False) as client:
            client.post(self.endpoint, json=request)
        return {"turn_id":"native-fixture-turn","completed":True,"turn_exit_reason":"text_response(1)","final_response":answer,
                "messages":[{"role":"assistant","content":answer}]}

    def close(self):
        pass
''',
    )
    credential = put(profile / "provider.json", raw({"api_key": "fake-fixture-key", "api_mode": "chat_completions",
                                                      "model": "glm-5.2", "provider": "fixture",
                                                      "base_url": ENDPOINT.removesuffix("/chat/completions")}))
    counter = put(root / "counter.py", b'''class FixtureCounter:
    model = "glm-5.2"
    renderer_sha256 = "a" * 64
    counter_sha256 = "b" * 64
    def count_upper_bound(self, wire):
        return 4
COUNTER = FixtureCounter()
''')
    packet = {"mission": "fixture-mission", "attempt": "fixture-attempt", "binding": "fixture-router",
              "payload": {"action": "suggest_request_recipient", "request_id": "fixture-request", "body": "Find a reviewer",
                          "candidate_members": ["peer"], "messages": []}}
    approval = {"schema": "hermes-c4-advisory-worker-authority-v1", "packet_sha256": pin(packet),
                "hostname": platform.node(), "expires_at_utc": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                "worker": file_ref(WORKER), "wire": file_ref(HERE / "c4_advisory_wire.py"),
                "boundary": file_ref(HERE / "c4_advisory_boundary.py"), "counter": counter,
                "profile": str(profile), "credential": credential, "provider": "fixture", "repo": str(repo),
                "state": str(state), "approved_transport_ips": ["192.0.2.27"],
                "policy": {"endpoint": ENDPOINT, "model": "glm-5.2", "renderer_sha256": "a" * 64,
                           "counter_sha256": "b" * 64, "total_tokens": 12,
                           "completion_field": "max_tokens", "reasoning_parameters": [["enable_thinking", False]]}}
    return root, state, packet, approval


def _run(configured, *, query=False, packet=None):
    root, _, original, scope = configured
    authority = put(root / "authority.json", raw(scope))
    argv = [sys.executable, "-I", "-B", str(HERE / "c4_advisory_worker.py"), authority["path"], authority["sha256"]]
    if query:
        argv.append("--query-only")
    return subprocess.run(argv, input=raw(packet or original), capture_output=True, check=False, timeout=30)


def test_actual_closed_worker_reuses_raw_terminal_after_cold_lookup(configured):
    _, state, packet, scope = configured
    first = _run(configured)
    assert first.returncode == 0, first.stderr.decode()
    result = json.loads(first.stdout)
    assert result["source_sha256"] == WORKER_PIN and result["mode"] == "closed"
    assert result["status"] == "completed" and result["native_id"] == "native-fixture-turn"
    assert result["max_turns"] == 1 and result["max_reads"] == 0 and result["captures"] == []
    assert result["usage"]["total_tokens"] == 10 and result["provider_requests"][0]["advisory_budget"]["total_cap"] == 12
    folder = state / pin([packet["mission"], packet["attempt"]])
    assert (folder / "dispatched").exists() and (folder / "fixture-provider-count").read_bytes() == b"sent\n"
    persisted = (folder / "progress.json").read_bytes()
    for query in (True, False):
        cold = _run(configured, query=query)
        assert cold.returncode == 0, cold.stderr.decode()
        assert json.loads(cold.stdout) == dict(result, receipt_replay=True)
    Path(scope["credential"]["path"]).unlink()
    assert json.loads(_run(configured, query=True).stdout) == dict(result, receipt_replay=True)
    assert (folder / "fixture-provider-count").read_bytes() == b"sent\n"
    assert (folder / "progress.json").read_bytes() == persisted


@pytest.mark.parametrize("drift", ["packet", "worker", "guard", "credential", "counter-bytes", "expired"])
def test_sealed_mismatches_fail_before_worker_launch(configured, drift):
    _, state, packet, scope = configured
    if drift == "packet":
        packet = dict(packet, payload=dict(packet["payload"], body="outside frozen scope"))
    elif drift == "expired":
        scope["expires_at_utc"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    else:
        field = {"worker": "worker", "guard": "boundary", "credential": "credential", "counter-bytes": "counter"}[drift]
        scope[field]["sha256"] = "0" * 64
    failed = _run(configured, packet=packet)
    assert failed.returncode != 0 and not failed.stdout
    assert not list(state.iterdir())


def test_incompatible_approved_counter_cannot_dispatch(configured):
    _, state, packet, scope = configured
    scope["policy"]["counter_sha256"] = "e" * 64
    failed = _run(configured)
    assert failed.returncode == 0
    unknown = json.loads(failed.stdout)
    assert unknown["status"] == "unknown" and unknown["usage"] is None
    folder = state / pin([packet["mission"], packet["attempt"]])
    assert not any((folder / name).exists() for name in ("dispatched", "provider.json", "fixture-provider-count"))
