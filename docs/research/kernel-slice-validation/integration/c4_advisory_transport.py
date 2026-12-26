"""Local CLI adapter for the original C4 advisory handoff on a v6 ledger.

The trusted controller supplies the independently pinned worker authority and
entry point. Compatibility admission IDs name local durable acceptances. They
are neither Gateway admissions nor the worker's later native turn IDs.
"""

from base64 import b64decode, b64encode
from datetime import datetime
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector
import subprocess
from tempfile import TemporaryFile
from time import monotonic

from collab_runtime.store import Rejected, canonical, digest, one, record

from c4_advisory_receipt import AdvisoryReceiptScope, verify_advisory_receipt
from c4_advisory_wire import AdvisoryWirePolicy
from c4_advisory_worker import _active, _authority, _pinned, _stage
from c4_native_router import AdvisoryRequest, AdvisoryRoute, _HANDOFF, _ROUTE, _deadline_elapsed, _event, _job, _require_active


ORIGIN = "c4-local-worker"
ACCEPTED = "c4_advisory_local_accepted"
WORKER_RECEIPT = "c4_advisory_local_worker_receipt"
MAX_PACKET_BYTES = 512 * 1024
MAX_RECEIPT_BYTES = 64 * 1024
TERMINAL_WORKER_STATES = {"completed", "failed"}


class _ReadbackUnavailable(ConnectionError):
    """No worker response was obtained through the exact scoped invocation."""


def _read_stdout(process, deadline):
    output = bytearray()
    fd = process.stdout.fileno()
    with DefaultSelector() as selector:
        selector.register(fd, EVENT_READ)
        while selector.select(max(0, deadline - monotonic())):
            try:
                chunk = os.read(fd, min(16384, MAX_RECEIPT_BYTES + 1 - len(output)))
            except OSError:
                if output:
                    raise ValueError("local worker response is incomplete") from None
                raise
            if not chunk:
                return bytes(output)
            output.extend(chunk)
            if len(output) > MAX_RECEIPT_BYTES:
                raise ValueError("local worker receipt exceeded the response bound")
            if monotonic() >= deadline:
                break
    if output:
        raise ValueError("local worker response is incomplete")
    raise _ReadbackUnavailable("original local worker response is unavailable")


def _run_cli(argv, *, input, timeout, capture_output, check):
    """Limit the stdout pipe before parsing it and discard untrusted stderr."""
    deadline = monotonic() + timeout
    with TemporaryFile() as source:
        source.write(input)
        source.seek(0)
        with subprocess.Popen(argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={"PATH": os.defpath, "LANG": "en_US.UTF-8", "NO_COLOR": "1"},
                              start_new_session=True) as process:
            try:
                output = _read_stdout(process, deadline)
                try:
                    code = process.wait(timeout=max(0, deadline - monotonic()))
                except subprocess.TimeoutExpired:
                    if output:
                        raise ValueError("local worker did not exit after its response") from None
                    raise
            finally:
                if process.poll() is None:
                    process.kill()
    return subprocess.CompletedProcess(argv, code, stdout=output)


def _verify_receipt(raw, *, original_packet, scope, expected_native_id):
    fields = dict(scope["policy"])
    fields["reasoning_parameters"] = tuple(map(tuple, fields["reasoning_parameters"]))
    receipt_scope = AdvisoryReceiptScope(packet_sha256=scope["packet_sha256"], hostname=scope["hostname"],
                                         worker_sha256=scope["worker"]["sha256"], provider=scope["provider"],
                                         policy=AdvisoryWirePolicy(**fields))
    return verify_advisory_receipt(raw, original_packet=original_packet, scope=receipt_scope,
                                   expected_native_id=expected_native_id)


def _previous(db, mission, attempt, local_id):
    values = []
    for row in db.execute("SELECT details FROM journal WHERE mission=? AND event=? AND subject=? ORDER BY rowid",
                          (mission, WORKER_RECEIPT, attempt)):
        value = json.loads(row[0])
        if value["local_id"] != local_id or value["origin"] != ORIGIN:
            raise ValueError("advisory native receipt differs from local acceptance")
        values.append(value)
    return values


def _retained_raw(row):
    encoded = row["raw_base64"]
    if not isinstance(encoded, str) or len(encoded) > ((MAX_RECEIPT_BYTES + 2) // 3) * 4:
        raise ValueError("archived local worker receipt is unbounded")
    raw = b64decode(encoded, validate=True)
    if not 0 < len(raw) <= MAX_RECEIPT_BYTES or sha256(raw).hexdigest() != row["receipt_sha256"]:
        raise ValueError("archived local worker bytes differ from their original digest")
    return raw


def _stable_prior(rows, current):
    for prior in rows:
        for key in ("worker_turn_id", "provider_response_id", "usage"):
            if prior[key] is not None and prior[key] != current[key]:
                return False
        if prior["worker_receipt_fingerprint"] != current["worker_receipt_fingerprint"]:
            # Reconcile earlier rows that only marked verified advice as complete.
            if prior["worker_terminal"] or json.loads(_retained_raw(prior)).get("status") in TERMINAL_WORKER_STATES:
                return False
    return True


class AdvisoryWorkerTransport:
    """Expose only submit and original-input lookup for a single approved C4 lane.

    ``authority`` and ``entrypoint`` are absolute paths paired with SHA-256
    digests recorded by the authorized operator. ``python`` is the exact
    absolute invocation path, which may be a venv symlink. Its current target
    bytes are independently bound to the acceptance. Only the frozen route can
    reach the CLI. An uncertain original can be queried but never redriven.
    """

    def __init__(self, kernel, route, *, authority, entrypoint, python, run=None):
        self.kernel = kernel
        self.route = route
        self.authority = Path(authority[0]), authority[1]
        self.entrypoint = Path(entrypoint[0]), entrypoint[1]
        self.python = Path(python)
        self.run = _run_cli if run is None else run

    def _configuration(self, route):
        if type(route) is not AdvisoryRoute or route != self.route or route.policy_sha256 != self.authority[1]:
            raise ValueError("advisory route is outside the independently authorized file")
        approval, scope, _ = _authority(*self.authority)
        entrypoint, _ = _pinned(dict(zip(("path", "sha256"), self.entrypoint, strict=True)))
        _pinned(scope["worker"])
        if (type(scope["policy"]["total_tokens"]) is not int or scope["policy"]["total_tokens"] != route.max_tokens
                or not self.python.is_absolute() or not self.python.is_file() or not os.access(self.python, os.X_OK)):
            raise ValueError("advisory budget or local executable differs from authorization")
        with self.python.open("rb") as executable:
            python_sha256 = file_digest(executable, "sha256").hexdigest()
        argv = [str(self.python), "-I", "-B", str(entrypoint), str(approval), self.authority[1]]
        if any(len(value) > 4096 for value in argv):
            raise ValueError("advisory local command exceeds its bounded arguments")
        return scope, argv, python_sha256

    def _ledger(self, db, attempt, scope, argv, python_sha256):
        if db.execute("PRAGMA user_version").fetchone()[0] != 6:
            raise ValueError("advisory local handoff requires a v6 collaboration ledger")
        mission = one(db, "SELECT mission FROM attempts WHERE id=?", (attempt,))[0]
        frozen = _event(db, mission, _ROUTE, attempt)
        if not frozen:
            raise ValueError("missing advisory route freeze")
        origin, row, envelope, proof = _job(db, AdvisoryRequest(**frozen["request"]), self.route)
        route_pin = digest(proof)
        if frozen != proof or proof["attempt"] != attempt or _event(db, mission, _HANDOFF, attempt) != {
            "route_sha256": route_pin,
        }:
            raise ValueError("missing original advisory handoff")
        packet = {"mission": mission, "attempt": attempt, "binding": self.route.binding,
                  "payload": json.loads(row["payload"])}
        _stage(packet, scope)
        if self.route.session_id != "hm-" + digest([mission, attempt, self.route.binding]):
            raise ValueError("local worker session differs from original route")
        fact = {"origin": ORIGIN, "route_sha256": route_pin, "input_digest": row["payload_hash"],
                "packet_sha256": scope["packet_sha256"], "principal": self.route.submission_principal,
                "session_id": self.route.session_id, "authority_sha256": self.authority[1],
                "worker_sha256": scope["worker"]["sha256"], "entrypoint_sha256": self.entrypoint[1],
                "command_sha256": digest([argv, python_sha256])}
        fact["local_id"] = "c4-local-" + digest(fact)
        return origin, row, envelope, packet, fact

    def _launch(self, argv, packet, *, query):
        payload = canonical(packet).encode()
        if len(payload) > MAX_PACKET_BYTES:
            raise ConnectionError("local worker input exceeded its bound")
        try:
            reply = self.run(argv + (["--query-only"] if query else []), input=payload, capture_output=True,
                             check=False, timeout=30 if query else 650)
        except subprocess.TimeoutExpired as failure:
            if failure.output:
                raise ValueError("local worker response is incomplete") from None
            raise _ReadbackUnavailable("original local worker response is unavailable") from None
        except OSError:
            raise _ReadbackUnavailable("original local worker response is unavailable") from None
        if (type(reply.returncode) is not int or reply.returncode or type(reply.stdout) is not bytes
                or not 0 < len(reply.stdout) <= MAX_RECEIPT_BYTES):
            raise ValueError("invalid local worker response")
        return reply.stdout

    def _receipt(self, raw, packet, scope, fact, *, archived=None):
        mission, attempt = packet["mission"], packet["attempt"]
        local_id = fact["local_id"]
        with self.kernel.store.transaction(write=False) as db:
            before = _previous(db, mission, attempt, local_id)
        known = next((row["worker_turn_id"] for row in reversed(before) if row["worker_turn_id"] is not None), None)
        verified = _verify_receipt(raw, original_packet=packet, scope=scope, expected_native_id=known)
        if verified is None:
            return None
        if (verified.session_id != self.route.session_id or verified.receipt_sha256 != sha256(raw).hexdigest()
                or verified.status not in {"running", "unknown", "completed"}):
            raise ValueError("verified response differs from original local session")
        envelope = json.loads(raw)
        envelope.pop("receipt_replay", None)
        evidence = {"origin": ORIGIN, "local_id": local_id, "status": verified.status,
                    "worker_turn_id": verified.native_id, "provider_response_id": verified.provider_response_id,
                    "usage": verified.usage, "result_sha256": digest(verified.result),
                    "worker_terminal": envelope.get("status") in TERMINAL_WORKER_STATES,
                    "worker_receipt_fingerprint": digest(envelope),
                    "receipt_sha256": verified.receipt_sha256, "raw_base64": b64encode(raw).decode("ascii")}
        if archived is not None and evidence != dict(archived, worker_terminal=evidence["worker_terminal"]):
            raise ValueError("archived local worker receipt differs from its retained proof")
        with self.kernel.store.transaction(write=archived is None) as db:
            retained = _previous(db, mission, attempt, local_id)
            if _event(db, mission, ACCEPTED, attempt) != fact or not _stable_prior(retained, evidence):
                raise ValueError("local worker response conflicts with previously retained original evidence")
            if archived is not None and archived not in retained:
                raise ValueError("archived local worker proof is unavailable")
            if archived is None and evidence not in retained:
                record(db, mission, WORKER_RECEIPT, attempt, **evidence)
        status = {"running": "started", "unknown": "unknown", "completed": "terminal"}[verified.status]
        normalized = {"origin": ORIGIN, "admission_id": local_id, "status": status,
                      "ref": {"profile_id": self.route.authority, "session_id": self.route.session_id},
                      "worker_turn_id": verified.native_id, "raw_receipt_sha256": verified.receipt_sha256}
        if verified.usage is not None:
            normalized["usage"] = verified.usage
        if status == "terminal":
            normalized.update(outcome="completed", result=verified.result)
        return normalized

    def _archived_receipt(self, packet, configuration, fact):
        if self._configuration(self.route) != configuration:
            return None
        with self.kernel.store.transaction(write=False) as db:
            rows = _previous(db, packet["mission"], packet["attempt"], fact["local_id"])
        retained = next((row for row in reversed(rows) if row["status"] == "completed" or row["usage"] is not None), None)
        if retained is None:
            return None
        receipt = self._receipt(_retained_raw(retained), packet, configuration[0], fact, archived=retained)
        if receipt is not None and receipt["status"] == "started":
            receipt["status"] = "unknown"
        return receipt

    def submit_advisory(self, params, *, route):
        try:
            scope, argv, executable = self._configuration(route)
            attempt = params["input_id"]
            with self.kernel.store.transaction() as db:
                origin, row, envelope, packet, fact = self._ledger(db, attempt, scope, argv, executable)
                expected = {"input_id": attempt, "session_id": route.session_id,
                            "submission_principal": route.submission_principal, "text": row["payload"]}
                if params != expected:
                    raise ValueError("advisory submit differs from original scope")
                previous = _event(db, packet["mission"], ACCEPTED, attempt)
                if previous is not None:
                    if previous != fact:
                        raise ValueError("local worker acceptance differs from original authorization")
                    raise ConnectionError("original local worker requires receipt lookup")
                _require_active(db, origin, row, envelope)
                if row["state"] != "claimed" or _deadline_elapsed(envelope, self.kernel.clock()):
                    raise ValueError("original advisory is not available for local submit")
                _active(scope)
                deadline = envelope["deadline"]
                if deadline is not None and datetime.fromisoformat(scope["expires_at_utc"]).timestamp() > deadline:
                    raise ValueError("local worker authority extends past the original advisory deadline")
                record(db, packet["mission"], ACCEPTED, attempt, **fact)
        except ConnectionError:
            raise
        except (AttributeError, KeyError, OSError, TypeError, ValueError, Rejected):
            raise Rejected("router_local_scope_mismatch") from None
        try:
            receipt = self._receipt(self._launch(argv, packet, query=False), packet, scope, fact)
        except (AttributeError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
            raise ConnectionError("original local worker did not return a valid receipt") from None
        if receipt is None or receipt["status"] == "unknown":
            raise ConnectionError("original local worker requires receipt lookup")
        return receipt

    def lookup_advisory_receipt(self, params, *, route):
        try:
            configuration = self._configuration(route)
            scope, argv, executable = configuration
            attempt = params["request_id"]
            with self.kernel.store.transaction(write=False) as db:
                _, row, _, packet, fact = self._ledger(db, attempt, scope, argv, executable)
                expected = {"request_id": attempt, "session_id": route.session_id, "principal_id": route.submission_principal,
                            "input_digest": row["payload_hash"], "include_result": True}
                if (params != expected or params["include_result"] is not True
                        or _event(db, packet["mission"], ACCEPTED, attempt) != fact):
                    return {"receipt": None}
            try:
                raw = self._launch(argv, packet, query=True)
            except _ReadbackUnavailable:
                return {"receipt": self._archived_receipt(packet, configuration, fact)}
            receipt = self._receipt(raw, packet, scope, fact)
            if receipt is None:  # The verifier uses None only for the exact worker missing sentinel.
                receipt = self._archived_receipt(packet, configuration, fact)
            return {"receipt": receipt}
        except (AttributeError, KeyError, OSError, TypeError, ValueError, Rejected, subprocess.SubprocessError):
            return {"receipt": None}
