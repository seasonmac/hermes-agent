"""Read-only owner proof on the explicitly opted-in private field listener."""

from datetime import UTC, datetime
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
from uuid import UUID

from collab_runtime import feishu_bridge, store
from collab_runtime.store import canonical, digest
from private_field_admission import roster_sha256


_ROUTE = "/v1/resident-witness"
_REQUEST = b"hermes-resident-witness-request-v1\x00"
_RESPONSE = b"hermes-resident-witness-response-v1\x00"
_HEX = re.compile(r"[0-9a-f]{64}")


def enabled(policy, windows):
    opt_in = policy.get("resident_witness_v1", False)
    if type(opt_in) is not bool or (opt_in and not windows):
        raise ValueError("resident witness requires the explicit field admission policy")
    return opt_in


def _proof(token, domain, value):
    return hmac.digest(token.encode(), domain + canonical(value).encode(), "sha256").hex()


def _boot_id(psutil):
    if psutil.LINUX:
        return str(UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))
    if psutil.MACOS:
        import ctypes

        # Read the kernel boot session directly to avoid shell or argv discovery.
        sysctl = ctypes.CDLL(None, use_errno=True).sysctlbyname
        sysctl.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                           ctypes.c_void_p, ctypes.c_size_t)
        buffer = ctypes.create_string_buffer(64)
        length = ctypes.c_size_t(len(buffer))
        if sysctl(b"kern.bootsessionuuid", buffer, ctypes.byref(length), None, 0) == 0:
            return str(UUID(buffer.value.decode("ascii")))
    raise ValueError("resident witness requires a native boot session ID")


def _immutable_tree(package, loaded):
    if package.stat().st_mode & 0o222:
        raise ValueError("resident source package must be read-only")
    if any(Path(origin).resolve(strict=True) != package / member for member, origin in loaded.items()):
        raise ValueError("resident source was loaded from different packages")
    release = sha256()
    paths = sorted(package.rglob("*"), key=lambda item: item.relative_to(package).as_posix())
    for path in paths:
        mode = path.lstat().st_mode
        if mode & 0o222 or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise ValueError("resident source package contains a writable or nonregular member")
        if stat.S_ISREG(mode):
            name = path.relative_to(package).as_posix()
            release.update(name.encode() + b"\x00" + sha256(path.read_bytes()).digest())
    return release.hexdigest()


def _listener_port(http):
    listener = http.socket
    host, port = listener.getsockname()
    if (host != "127.0.0.1" or listener.type != socket.SOCK_STREAM
            or not stat.S_ISSOCK(os.fstat(listener.fileno()).st_mode)):
        raise ValueError("resident witness requires the live loopback listener")
    return port


class _Witness:
    def __init__(self, http, bridge, config_bytes, template_sha256, service_file, admission_file):
        import psutil

        if bridge.lead != "mac" or set(bridge.nodes) != {"mac", "ubuntu"}:
            raise ValueError("resident witness requires the sealed Mac and Ubuntu roles")
        self.http = http
        self.process = psutil.Process()
        self.store = bridge.kernel.store
        self.tokens = {role: node["token"] for role, node in bridge.nodes.items()}
        self.roster = roster_sha256(bridge.config)
        field = bridge.private["field_admission_v1"]
        if (field["roster_sha256"], field["budget"], field["reserve"]) != (
            self.roster, bridge.config.get("budget", 1000000), bridge.config.get("reserve", 10000),
        ):
            raise ValueError("resident witness route differs from the sealed field policy")
        package = Path(service_file).resolve(strict=True).parent
        loaded = {
            "private_feishu_service.py": service_file,
            "private_field_admission.py": admission_file,
            "private_resident_witness.py": __file__,
            "collab_runtime/feishu_bridge.py": feishu_bridge.__file__,
            "collab_runtime/store.py": store.__file__,
        }
        database = Path(bridge.config["database"])
        if database != self.store.path or database.resolve(strict=True) != database:
            raise ValueError("resident store path must be absolute and canonical")
        port = _listener_port(http)
        if type(bridge.config["port"]) is not int or port != bridge.config["port"]:
            raise ValueError("resident witness listener differs from the loaded controller config")
        self.facts = {
            "pid": self.process.pid,
            "boot_id": _boot_id(psutil),
            "started_at_utc": datetime.fromtimestamp(self.process.create_time(), UTC).isoformat(),
            "listener_pid": self.process.pid,
            "listener_port": port,
            "package": str(package),
            "release": _immutable_tree(package, loaded),
            "database": str(database),
            "policy_sha256": digest(bridge.private),
            "controller_roster_sha256": sha256(config_bytes).hexdigest(),
            "default_template_sha256": template_sha256,
        }
        self.identity = self._store_identity()

    def _store_identity(self):
        import psutil

        path = self.store.path
        initial = path.lstat()
        if not stat.S_ISREG(initial.st_mode) or initial.st_mode & 0o077:
            raise ValueError("resident ledger must be an owner-only regular file")
        with self.store.transaction(write=False) as db:
            db.execute("PRAGMA query_only=ON")
            scope = db.execute("SELECT scope FROM feishu_binding WHERE singleton=1").fetchone()
            details = db.execute("PRAGMA database_list").fetchall()
            if (scope is None or sha256(scope[0].encode()).hexdigest() != self.roster
                    or len(details) != 1 or details[0]["name"] != "main" or Path(details[0]["file"]) != path
                    or db.execute("PRAGMA journal_mode").fetchone()[0] not in {"delete", "truncate", "persist"}):
                raise ValueError("resident SQLite read is outside the sealed controller ledger")
            # SQLite keeps its main DB descriptor open throughout this read transaction.
            try:
                files = [item for item in self.process.open_files() if Path(item.path) == path]
            except psutil.Error as error:
                raise ValueError("unable to identify the resident SQLite descriptor") from error
            if not files or not all(os.path.samestat(initial, os.fstat(item.fd)) for item in files):
                raise ValueError("resident SQLite descriptor does not match the configured ledger")
            if not os.path.samestat(initial, path.lstat()):
                raise ValueError("resident SQLite ledger changed during the proof")
        return initial.st_dev, initial.st_ino

    def observe(self, role, challenge):
        if os.getpid() != self.process.pid or _listener_port(self.http) != self.facts["listener_port"]:
            raise ValueError("resident listener no longer belongs to the observed process")
        device, inode = self._store_identity()
        if (device, inode) != self.identity:
            raise ValueError("resident SQLite ledger differs from the startup ledger")
        facts = dict(
            self.facts, role=role, challenge=challenge, checked_at_utc=datetime.now(UTC).isoformat(),
            database_device=device, database_inode=inode,
        )
        return dict(facts, proof=_proof(self.tokens[role], _RESPONSE, facts))


def bind(http, bridge, *, config_bytes, template_sha256, service_file, admission_file):
    """Install the witness on the same already bound socket as the normal field service."""
    witness = _Witness(http, bridge, config_bytes, template_sha256, service_file, admission_file)
    base = http.RequestHandlerClass

    class Handler(base):
        def do_POST(self):
            if self.path != _ROUTE:
                return super().do_POST()
            if self.client_address[0] != "127.0.0.1" or self.connection.getsockname() != http.socket.getsockname():
                return self.respond(403, {"error": "unauthorized"})
            self.connection.settimeout(5)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 1024:
                    raise ValueError("invalid length")
                data = json.loads(self.rfile.read(size))
                if (not isinstance(data, dict) or set(data) != {"challenge", "role", "proof"}
                        or not all(isinstance(value, str) for value in data.values())
                        or not _HEX.fullmatch(data["challenge"]) or not _HEX.fullmatch(data["proof"])):
                    raise ValueError("invalid witness request")
            except (OSError, ValueError):
                return self.respond(400, {"error": "invalid_payload"})
            role, challenge = data["role"], data["challenge"]
            token = witness.tokens.get(role)
            if token is None or not hmac.compare_digest(data["proof"], _proof(token, _REQUEST, [role, challenge])):
                return self.respond(403, {"error": "unauthorized"})
            try:
                report = witness.observe(role, challenge)
            except (OSError, sqlite3.Error, ValueError):
                return self.respond(409, {"error": "resident_witness_unavailable"})
            return self.respond(200, report)

    http.RequestHandlerClass = Handler
