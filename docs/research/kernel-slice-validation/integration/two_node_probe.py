#!/usr/bin/env python3
"""Verify one authenticated SSH fixture and a local, durable artifact handoff."""

import argparse
import json
import platform
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path


WORKER = r"""
import csv
import hashlib
import io
import json
import platform
import sys

raw = sys.stdin.buffer.read(8193)
if len(raw) > 8192:
    raise SystemExit('fixture exceeds size limit')
request = json.loads(raw)
payload = request['payload']
frozen = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
payload_hash = hashlib.sha256(frozen.encode()).hexdigest()
if payload_hash != request['payload_hash']:
    raise SystemExit('frozen input hash mismatch')
source = payload['source']
if hashlib.sha256(source.encode()).hexdigest() != payload['source_hash']:
    raise SystemExit('fixture source hash mismatch')
rows = list(csv.DictReader(io.StringIO(source)))
if len(rows) != 1 or rows[0]['dataset'] != 'fixture':
    raise SystemExit('unexpected fixture records')
artifact = json.dumps({'units': rows[0]['unit']}, sort_keys=True, separators=(',', ':'))
print(json.dumps({
    'hostname': platform.node(),
    'machine': platform.machine(),
    'system': platform.system(),
    'challenge': payload['challenge'],
    'attempt': request['attempt'],
    'binding': request['binding'],
    'payload_hash': payload_hash,
    'source_hash': payload['source_hash'],
    'artifact': artifact,
    'artifact_hash': hashlib.sha256(artifact.encode()).hexdigest(),
}))
"""
SOURCE = "dataset,unit\nfixture,百万元\n"
MISSION = "two-node-fixture"
PHASE = "artifact-handoff"


class ProbeError(RuntimeError):
    pass


def content_hash(text):
    return sha256(text.encode()).hexdigest()


def worker_command(target, port):
    if target is None:
        return [sys.executable, "-I", "-B", "-c", WORKER]
    return [
        "ssh",
        "-T",
        "-x",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ControlPath=none",
        "-o",
        "ConnectTimeout=10",
        "-p",
        str(port),
        target,
        "python3 -I -B -c " + shlex.quote(WORKER),
    ]


def run_worker(command, claim, local_host, expect_host, *, local_self_test):
    request = {
        "attempt": claim.attempt_id,
        "binding": claim.binding,
        "payload": claim.payload,
        "payload_hash": claim.payload_hash,
    }
    try:
        completed = subprocess.run(
            command,
            input=json.dumps(request).encode(),
            capture_output=True,
            timeout=25,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ProbeError(f"worker transport failed ({type(error).__name__})") from error
    if completed.returncode:
        raise ProbeError(f"worker process exited with status {completed.returncode}")
    try:
        reply = json.loads(completed.stdout)
    except ValueError as error:
        raise ProbeError("worker returned invalid JSON") from error
    if not isinstance(reply, dict):
        raise ProbeError("worker did not return an object")
    host = reply.get("hostname")
    if not isinstance(host, str) or not host or (expect_host and host != expect_host):
        raise ProbeError("worker hostname did not match the expected device")
    if (
        not local_self_test
        and host.rstrip(".").casefold() == local_host.rstrip(".").casefold()
    ):
        raise ProbeError("worker and controller reported the same hostname")
    expected = {
        "attempt": request["attempt"],
        "binding": request["binding"],
        "challenge": claim.payload["challenge"],
        "payload_hash": claim.payload_hash,
        "source_hash": claim.payload["source_hash"],
    }
    if any(reply.get(key) != value for key, value in expected.items()):
        raise ProbeError("worker reply did not match the claimed work item")
    artifact = reply.get("artifact")
    if not isinstance(artifact, str) or content_hash(artifact) != reply.get(
        "artifact_hash"
    ):
        raise ProbeError("worker artifact checksum did not match its content")
    return reply


def setup_phase(kernel, workflow):
    kernel.bootstrap(MISSION, PHASE, ("remote-worker", "local-owner"), 8)
    kernel.bind(MISSION, "ssh-worker", "remote-worker", "stdio-fixture", "worker")
    kernel.bind(MISSION, "local-owner", "local-owner", "local-fixture", "controller")
    kernel.add_step(MISSION, "extract", "remote-worker")
    kernel.add_step(MISSION, "verify", "local-owner")
    kernel.add_dependency(MISSION, "verify", "extract")
    steps = {
        step: {
            "action": "run_step",
            "step": step,
            "step_revision": 1,
            "reserve": 1,
            "on": {"completed": next_step},
            "default": "stopped",
        }
        for step, next_step in (("extract", "verify"), ("verify", "done"))
    }
    proposal = {
        "start": "extract",
        "max_turns": 2,
        "max_budget": 2,
        "nodes": {**steps, "done": {"action": "end"}, "stopped": {"action": "end"}},
    }
    workflow.install(MISSION, PHASE, proposal, expected_control_version=1)


def exercise(args, scratch):
    from collab_runtime.kernel import Kernel
    from collab_runtime.workflow import Workflow

    database = scratch / "controller.sqlite"
    kernel = Kernel(database)
    workflow = Workflow(kernel)
    setup_phase(kernel, workflow)
    payload = {
        "source": SOURCE,
        "source_hash": content_hash(SOURCE),
        "challenge": secrets.token_hex(16),
    }
    attempt = workflow.admit(MISSION, PHASE, 1, "ssh-worker", payload)
    claim = kernel.claim(attempt.attempt_id)
    if claim is None:
        raise ProbeError("worker claim was not admitted")
    local_host = platform.node()
    try:
        reply = run_worker(
            worker_command(args.ssh_target, args.port),
            claim,
            local_host,
            args.expect_remote_hostname,
            local_self_test=args.local_self_test,
        )
    except ProbeError:
        kernel.unknown(claim.attempt_id)
        raise

    # Reopen the controller store and commit the pinned reply to the original Attempt.
    kernel = Kernel(database)
    workflow = Workflow(kernel)
    current = kernel.attempt(claim.attempt_id)
    if current.state != "claimed" or current.payload_hash != reply["payload_hash"]:
        raise ProbeError("controller did not preserve the original claim")
    native_id = "fixture-stdio:" + reply["challenge"]
    artifact_path = scratch / "handoff.json"
    artifact_path.write_text(reply["artifact"], encoding="utf-8")
    kernel.accept(current.attempt_id, native_id)
    kernel.finish(
        current.attempt_id,
        native_id,
        "completed",
        result={
            "artifact": artifact_path.name,
            "sha256": reply["artifact_hash"],
            "hostname": reply["hostname"],
        },
    )
    kernel.usage(current.attempt_id, "fixture-usage", 0, complete=True)
    kernel.verify(MISSION, "extract", "operator")
    if workflow.advance(MISSION, PHASE, 1) != {"node": "verify", "version": 2}:
        raise ProbeError("phase did not advance to the local verification step")

    delivery = workflow.admit(
        MISSION, PHASE, 2, "local-owner", {"sha256": reply["artifact_hash"]}
    )
    if kernel.claim(delivery.attempt_id) is None:
        raise ProbeError("local verification claim was not admitted")
    artifact = artifact_path.read_text(encoding="utf-8")
    if content_hash(artifact) != delivery.payload["sha256"] or json.loads(artifact) != {
        "units": "百万元"
    }:
        raise ProbeError(
            "received artifact failed local integrity or content verification"
        )
    kernel.accept(delivery.attempt_id, "fixture-local")
    kernel.finish(
        delivery.attempt_id,
        "fixture-local",
        "completed",
        result={"verified_artifact": delivery.payload["sha256"]},
    )
    kernel.usage(delivery.attempt_id, "fixture-usage", 0, complete=True)
    kernel.verify(MISSION, "verify", "operator")
    final = workflow.advance(MISSION, PHASE, 2)
    status = kernel.status(MISSION)
    if (
        final != {"node": "done", "version": 3}
        or status["reserved"]
        or len(status["attempts"]) != 2
    ):
        raise ProbeError("unexpected fixture state at delivery")
    return {
        "scope": "stateless stdio worker and temporary SQLite controller",
        "transport": "local_subprocess"
        if args.local_self_test
        else "ssh_verified_host_key",
        "distinct_devices_observed": not args.local_self_test,
        "controller_hostname": local_host,
        "worker_hostname": reply["hostname"],
        "worker_system": reply.get("system"),
        "worker_machine": reply.get("machine"),
        "worker_process_runs": 1,
        "attempts": len(status["attempts"]),
        "frozen_input_sha256": reply["payload_hash"],
        "artifact_sha256": delivery.payload["sha256"],
        "phase": final,
        "real_model_calls": 0,
        "production_node_recovery_tested": False,
        "feishu_tested": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--ssh-target", help="SSH user@host with an already trusted host key"
    )
    mode.add_argument("--local-self-test", action="store_true")
    parser.add_argument("--expect-remote-hostname")
    parser.add_argument("--port", type=int, default=22)
    args = parser.parse_args()
    if args.ssh_target and not re.fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*", args.ssh_target
    ):
        parser.error("use an explicit user@host with a DNS name or IPv4 address")
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    sys.path.insert(0, str(args.runtime.resolve() / "src"))
    try:
        with tempfile.TemporaryDirectory(prefix="collab-two-node-") as root:
            result = exercise(args, Path(root))
    except ProbeError as error:
        parser.exit(1, f"probe failed: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
