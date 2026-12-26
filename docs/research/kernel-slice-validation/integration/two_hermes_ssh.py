"""Run a neutral two-device exchange and recover a peer receipt over a new SSH connection."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import secrets
import selectors
import shlex
import subprocess
import sys


class LostPeerReturn(ConnectionError):
    """The test closed the SSH connection before the native receipt was delivered."""


def connect(target):
    return [
        "ssh",
        "-T",
        "-x",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ControlPath=none",
        "-o",
        "ConnectTimeout=15",
        target,
    ]


def create_transport(args, state_path, worker, fingerprint):
    contract = {
        "target": args.target,
        "hostname": args.peer_hostname,
        "worker_sha256": fingerprint,
        "remote_python": args.remote_python,
        "remote_repo": args.remote_repo,
        "local_repo": str(args.local_repo.resolve()),
        "local_python": sys.executable,
    }
    if state_path.exists():
        state = json.loads(state_path.read_text())
        if state["contract"] != contract:
            raise ValueError("existing run has a different transport or worker")
        return state
    ssh = connect(args.target)
    result = subprocess.check_output(
        ssh + ["hostname && mktemp -d /tmp/hermes-neutral.XXXXXXXX"],
        timeout=45,
        text=True,
    ).splitlines()
    if (
        len(result) != 2
        or result[0] != args.peer_hostname
        or not re.fullmatch(r"/tmp/hermes-neutral\.[a-zA-Z0-9]{8}", result[1])
    ):
        raise ValueError("unexpected peer hostname or scratch path")
    directory = result[1]
    remote = directory + "/neutral_hermes_node.py"
    checksum = (
        subprocess.check_output(
            ssh
            + [
                f"umask 077 && cat > {remote} && sha256sum {remote} && mkdir -m 700 {directory}/receipts"
            ],
            input=worker.read_bytes(),
            timeout=45,
        )
        .decode()
        .split()[0]
    )
    if checksum != fingerprint:
        raise ValueError("remote worker digest mismatch")
    state = {
        "contract": contract,
        "remote_scratch": directory,
        "nonce": secrets.token_hex(12),
    }
    temporary = state_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state))
    temporary.replace(state_path)
    return state


def interrupt_after_commit(command, packet):
    # The remote shell signals completion, but withholds the receipt and its native ID.
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as connection:
        try:
            connection.stdin.write(packet)
            connection.stdin.close()
            with selectors.DefaultSelector() as ready:
                ready.register(connection.stdout, selectors.EVENT_READ)
                if (
                    not ready.select(timeout=150)
                    or connection.stdout.readline() != b"receipt-stored\n"
                ):
                    raise RuntimeError(
                        "peer did not confirm committing the test receipt"
                    )
        finally:
            connection.terminate()
            try:
                connection.wait(timeout=5)
            except subprocess.TimeoutExpired:
                connection.kill()
    raise LostPeerReturn(
        "SSH connection closed after worker commit and before receipt delivery"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="existing SSH user@host")
    parser.add_argument("--peer-hostname", required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--remote-python", required=True)
    parser.add_argument("--remote-repo", required=True)
    parser.add_argument(
        "--local-repo", type=Path, default=Path(__file__).resolve().parents[4]
    )
    parser.add_argument("--runtime", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*", args.target
    ):
        parser.error("expected user@host")
    if args.peer_hostname.casefold() == platform.node().casefold():
        parser.error("expected two distinct hostnames")
    sys.path.insert(0, str(args.runtime.resolve() / "src"))
    from neutral_hermes_roundtrip import exercise

    root = args.work_dir.resolve()
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    receipts = root / "receipts"
    receipts.mkdir(exist_ok=True, mode=0o700)
    worker = Path(__file__).with_name("neutral_hermes_node.py")
    fingerprint = sha256(worker.read_bytes()).hexdigest()
    state = create_transport(args, root / "transport.json", worker, fingerprint)
    scratch = state["remote_scratch"]
    nonce = state["nonce"]

    def run_node(role, attempt, *, query_only=False):
        packet = json.dumps(
            {
                "role": role,
                "attempt": attempt.attempt_id,
                "binding": attempt.binding,
                "payload_hash": attempt.payload_hash,
                "payload": attempt.payload,
            }
        ).encode()
        if role == "peer":
            argv = [
                args.remote_python,
                "-I",
                "-B",
                scratch + "/neutral_hermes_node.py",
                "--repo",
                args.remote_repo,
                "--receipt-dir",
                scratch + "/receipts",
            ]
            if query_only:
                argv.append("--query-only")
            command = shlex.join(argv)
            ssh = connect(args.target)
            if not query_only:
                interrupt_after_commit(
                    ssh + [command + " > /dev/null && echo receipt-stored && sleep 8"],
                    packet,
                )
            command = ssh + [command]
        else:
            command = [
                sys.executable,
                "-I",
                "-B",
                str(worker),
                "--repo",
                str(args.local_repo),
                "--receipt-dir",
                str(receipts),
            ]
            if query_only:
                command.append("--query-only")
        completed = subprocess.run(
            command, input=packet, stdout=subprocess.PIPE, timeout=150, check=True
        )
        return json.loads(completed.stdout)

    try:
        report = exercise(
            root / "mission.sqlite",
            run_node,
            source_sha256=fingerprint,
            hosts={"lead": platform.node(), "peer": args.peer_hostname},
            nonce=nonce,
            mission="neutral-" + nonce,
        )
    except LostPeerReturn:
        # execute() already marks the original claim unknown. Start a fresh controller process.
        (root / "injected-disconnect.json").write_text(
            json.dumps({"mission": "neutral-" + nonce})
        )
        os.execv(
            sys.executable,
            [sys.executable, "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
        )
    report["ssh_disconnect_injected"] = (root / "injected-disconnect.json").exists()
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    (root / "report.json").write_text(output)
    print(output, end="")


if __name__ == "__main__":
    main()
