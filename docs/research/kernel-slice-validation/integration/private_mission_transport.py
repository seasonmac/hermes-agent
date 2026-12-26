"""Run one immutable Hermes packet on an operator-pinned local or SSH node."""

import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import time

from collab_runtime.store import canonical, digest
from two_hermes_ssh import connect


MAX_RENDERED_EXCERPT_CHARS = 11000
MAX_RENDERED_EXCERPT_BYTES = 4 * MAX_RENDERED_EXCERPT_CHARS
_READ_EXCERPT = """\
from contextlib import ExitStack
import hashlib, os, stat, sys

state, folder, pin, declared, max_chars = sys.argv[1:]
declared = int(declared)
with ExitStack() as opened:
    parent = None
    for name in (state, folder, 'excerpts'):
        parent = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        opened.callback(os.close, parent)
        owner = os.fstat(parent)
        if owner.st_uid != os.getuid() or owner.st_mode & 0o077:
            raise ValueError('rendered excerpt directory is not owner-private')
    fd = os.open(pin, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    with os.fdopen(fd, 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size != declared:
            raise ValueError('rendered excerpt file is not a bounded, owner-private regular file')
        data = handle.read(declared + 1)
    if len(data) != declared or hashlib.sha256(data).hexdigest() != pin or len(data.decode('utf-8')) > int(max_chars):
        raise ValueError('rendered excerpt differs from its original digest or bounds')
    sys.stdout.buffer.write(data)
"""


def identity(packet):
    return {
        **{k: packet[k] for k in ("mission", "attempt", "binding")},
        "payload_hash": digest(packet["payload"]),
        "session_id": "hm-"
        + digest([packet[k] for k in ("mission", "attempt", "binding")]),
    }


def submission_receipt_digest(receipt):
    """Bind immutable native evidence using the original delivery form of the outer envelope."""
    if "receipt_replay" in receipt:
        return digest(dict(receipt, receipt_replay=False))
    return digest(receipt)


class NativeTurnFailed(RuntimeError):
    def __init__(self, receipt):
        super().__init__(
            "original native worker failed: "
            + str(receipt.get("detail", receipt.get("error", "failed")))
        )
        self.receipt = receipt
        # An intermediate successful research turn is not a receipt for a later failing turn.
        turns = receipt.get("turns") or []
        final = receipt.get("final_response")
        last = turns[-1] if turns else {}
        wire = receipt.get("provider_requests") or []
        interrupted = (
            receipt.get("status") == "failed" and receipt.get("native_completed") is False
            and last.get("native_completed") is False
            and last.get("native_exit_reason") == receipt.get("native_exit_reason")
            and receipt.get("native_exit_reason") in {"interrupted_during_api_call", "provider_output_limit"}
            and all(t.get("turn_id") != receipt.get("native_id") for t in turns[:-1])
            and wire and len(wire) == len(turns) and wire[-1].get("round") == len(turns)
            and wire[-1].get("http_status") == 200 and wire[-1].get("finish_reason") == "length"
        )
        format_error = last.get("format_error")
        rejected_final = (receipt.get("status") == "failed" and receipt.get("error") == "ValueError"
                          and receipt.get("native_completed") is True and last.get("native_completed") is True
                          and receipt.get("native_exit_reason") == last.get("native_exit_reason")
                          and isinstance(format_error,str) and format_error
                          and receipt.get("detail") == ("native response contract: " + format_error)[:160]
                          and all(t.get("turn_id") != receipt.get("native_id") for t in turns[:-1])
                          and wire and len(wire) == len(turns) and wire[-1].get("round") == len(turns)
                          and wire[-1].get("http_status") == 200 and wire[-1].get("finish_reason") == "stop")
        self.native_id = (receipt.get("native_id") if last.get("turn_id") == receipt.get("native_id")
                          and ((final and last.get("response") == final) or interrupted or rejected_final) else None)


def validate_receipt(route, packet, receipt):
    expected = {
        **identity(packet),
        "hostname": route["hostname"],
        "source_sha256": route["sha256"],
    }
    if any(receipt.get(k) != v for k, v in expected.items()):
        raise ValueError("native receipt differs from authorized input, node or worker")
    if receipt["status"] == "failed" and receipt.get("native_id"):
        turns = receipt.get("turns")
        if (
            not isinstance(turns, list)
            or not turns
            or turns[-1].get("turn_id") != receipt["native_id"]
        ):
            raise ValueError("failed native receipt has no matching observed turn")
    if receipt["status"] == "completed":
        turns = receipt.get("turns", [])
        if (
            not turns
            or not receipt.get("native_id")
            or (turns[-1]["turn_id"], turns[-1]["response"])
            != (receipt["native_id"], receipt.get("final_response"))
        ):
            raise ValueError("terminal response does not match final native turn")


def snapshot_sources(urls, receipt, read):
    captures = {}
    for url in urls:
        candidates = [
            c
            for c in receipt["captures"]
            if url in (c.get("url"), c.get("requested_url"))
            and c.get("status") == 200
            and c.get("truncated") is False
        ]
        if not candidates:
            raise ValueError(
                "proposal references an uncaptured or incomplete source: "
                + str(url)[:240]
            )
        source = candidates[-1]
        raw = read(source)
        if (
            len(raw) != source["bytes"]
            or hashlib.sha256(raw).hexdigest() != source["sha256"]
        ):
            raise ValueError("source bytes differ from native capture")
        captures[url] = raw
    return captures


class Route:
    def __init__(self, config):
        self.config = config

    def invoke(self, argv, **kwargs):
        if self.config.get("ssh"):
            argv = connect(self.config["ssh"]) + [shlex.join(argv)]
        return subprocess.check_output(argv, **kwargs)

    def receipt(self, packet, *, submit):
        cfg = self.config
        argv = [
            cfg["python"],
            "-I",
            "-B",
            cfg["worker"],
            "--repo",
            cfg["repo"],
            "--state",
            cfg["state"],
        ]

        def get(query):
            result = self.invoke(
                argv + (["--query-only"] if query else []),
                input=canonical(packet).encode(),
                timeout=650 if not query else 30,
            )
            return json.loads(result)

        if submit:
            actual = self.invoke(
                [
                    cfg["python"],
                    "-I",
                    "-c",
                    "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())",
                    cfg["worker"],
                ],
                timeout=30,
            )
            if actual.decode().strip() != cfg["sha256"]:
                raise ValueError("worker changed before admission")
            try:
                receipt = get(False)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                receipt = get(True)
        else:
            receipt = get(True)
        deadline = time.monotonic() + 620
        while receipt.get("status") == "running" and time.monotonic() < deadline:
            time.sleep(3)
            receipt = get(True)
        validate_receipt(cfg, packet, receipt)
        if receipt["status"] == "failed":
            raise NativeTurnFailed(receipt)
        if receipt["status"] != "completed":
            raise RuntimeError(
                "original native attempt did not finish: "
                + str(receipt.get("detail", receipt["status"]))
            )
        return receipt

    def query_terminal(self, packet, *, mode):
        """Read the original durable terminal envelope, even after its executable was replaced."""
        folder = PurePosixPath(self.config["state"]) / digest([packet["mission"], packet["attempt"]])

        def read(name):
            path = folder / name
            data = self.invoke(["cat", str(path)], timeout=30) if self.config.get("ssh") else Path(path).read_bytes()
            return json.loads(data)

        if read("packet.json") != packet:
            raise ValueError("original persisted worker packet differs from ledger")
        receipt = read("progress.json")
        if receipt.get("fingerprint") != digest([packet, mode]) or receipt.get("mode") != mode:
            raise ValueError("original worker mode or packet fingerprint mismatch")
        validate_receipt(self.config, packet, receipt)
        if receipt.get("status") == "failed":
            raise NativeTurnFailed({**receipt, "receipt_replay": True})
        if receipt.get("status") != "completed":
            raise RuntimeError("original native attempt is unresolved")
        return {**receipt, "receipt_replay": True}

    def capture_path(self, packet, source):
        sha = source["sha256"]
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValueError("invalid capture digest")
        folder = digest([packet["mission"], packet["attempt"]])
        path = PurePosixPath(self.config["state"]) / folder / "captures" / sha
        if str(path) != source["path"]:
            raise ValueError("capture outside bound worker state")
        return path

    def capture(self, packet, source):
        path = self.capture_path(packet, source)
        if not self.config.get("ssh"):
            return Path(path).read_bytes()
        # Raw public HTML can be large on the private inter-node link. Retrying this
        # immutable byte read is independent of the charged native turn and its admission.
        for attempt in range(3):
            try:
                content = self.invoke(["gzip", "-c", "--", str(path)], timeout=75)
                return gzip.decompress(content)
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
                if attempt == 2:
                    raise
                time.sleep(attempt + 1)

    def capture_excerpt(self, packet, source, *, receipt):
        """Read exact rendered bytes from a previously authenticated original public receipt."""
        mode = "public_research"
        if (
            not isinstance(receipt, dict) or not isinstance(source, dict)
            or receipt.get("status") not in {"completed", "failed"}
            or receipt.get("mode") != mode or receipt.get("fingerprint") != digest([packet, mode])
        ):
            raise ValueError("rendered excerpt requires its original terminal public packet receipt")
        validate_receipt(self.config, packet, receipt)
        captures = receipt.get("captures")
        if not isinstance(captures, list) or captures.count(source) != 1 or "error" in source:
            raise ValueError("rendered excerpt differs from its original receipt capture")
        witness = source.get("rendered_excerpt")
        if not isinstance(witness, dict) or witness.keys() != {"sha256", "bytes", "path"}:
            raise ValueError("rendered excerpt evidence is missing or invalid")
        pin, size = witness["sha256"], witness["bytes"]
        if (not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin)
                or type(size) is not int or not 0 <= size <= MAX_RENDERED_EXCERPT_BYTES):
            raise ValueError("rendered excerpt exceeds the permitted digest or byte bounds")
        raw_pin = source.get("sha256")
        if not isinstance(raw_pin, str) or not re.fullmatch(r"[0-9a-f]{64}", raw_pin) or "path" not in source:
            raise ValueError("rendered excerpt lacks an original raw capture")
        state = PurePosixPath(self.config["state"])
        attempt = self.capture_path(packet, source).parent.parent
        if not state.is_absolute() or witness["path"] != str(attempt / "excerpts" / pin):
            raise ValueError("rendered excerpt is outside the bound original capture state")
        try:
            raw = self.invoke(
                [self.config["python"], "-I", "-B", "-c", _READ_EXCERPT, str(state), attempt.name,
                 pin, str(size), str(MAX_RENDERED_EXCERPT_CHARS)],
                timeout=30, stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            raise ValueError("rendered excerpt file is unavailable or outside its bounds") from error
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != pin:
            raise ValueError("rendered excerpt differs from its original digest or byte length")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError("rendered excerpt is not UTF-8") from error
        if len(text) > MAX_RENDERED_EXCERPT_CHARS:
            raise ValueError("rendered excerpt exceeds the permitted character bound")
        return raw
