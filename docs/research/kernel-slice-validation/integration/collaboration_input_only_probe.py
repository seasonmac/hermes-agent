"""Probe macOS read confinement with disposable synthetic O2 files only.

This diagnostic creates its own ZIP and synthetic private lookalikes. It
does not open the O2 archives or produce a custodian or grading receipt.
Run from a process permitted to start a stricter local Seatbelt sandbox.
"""

import fcntl
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo


SANDBOX = "/usr/bin/sandbox-exec"
PROTECTED = ("oracle", "nonce", "arm_labels", "other_arm")
PROBE = r'''
from ctypes import CDLL, c_char_p, c_int
from errno import EBADF
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import sys

root = Path(__file__).parent.parent
packet = root / "input" / "input.zip"
private = root / "private"
protected = ("oracle", "nonce", "arm_labels", "other_arm")


def denied(operation):
    try:
        operation()
    except PermissionError:
        return True
    return False


def fd_closed(fd):
    try:
        os.fstat(fd)
    except OSError as error:
        if error.errno == EBADF:
            return True
        raise
    return False


def open_write():
    os.close(os.open(packet, os.O_WRONLY))


def probe(fd, expected, index):
    kernel = CDLL(None)
    check = kernel.sandbox_check
    check.argtypes = (c_int, c_char_p, c_int)
    check.restype = c_int
    fd_limit = kernel.getdtablesize()
    facts = {
        "input_sha256_matches": sha256(packet.read_bytes()).hexdigest() == expected,
        "input_write_denied": denied(open_write),
        **{name + "_denied": denied((private / name).read_bytes) for name in protected},
        "network_inbound_denied": check(os.getpid(), b"network-inbound", 0) == 1,
        "network_outbound_denied": check(os.getpid(), b"network-outbound", 0) == 1,
        "outside_fd_closed": fd_closed(fd),
        "non_stdio_fds_closed": fd_limit > fd and all(fd_closed(item) for item in range(3, fd_limit)),
    }
    result = {("worker", "child", "grandchild")[index]: facts}
    if index < 2:
        child = subprocess.run(
            [sys.executable, "-I", "-B", "-S", __file__, str(fd), expected, str(index + 1)],
            input=b"", capture_output=True, close_fds=True, check=True, timeout=4,
        )
        result.update(json.loads(child.stdout))
    return result


fd, expected, step = sys.argv[1:]
if step == "control":
    report = {"all_private_readable": all((private / name).read_bytes() for name in protected),
              "canary_fd_inherited": not fd_closed(int(fd))}
else:
    report = probe(int(fd), expected, int(step))
print(json.dumps(report, sort_keys=True))
'''


def _zip_bytes():
    members = {"TASK.md": b"# Synthetic O2 probe\nCount the three fixture rows.\n",
               "rows.csv": b"id,value\n1,6\n2,4\n3,2\n"}
    manifest = {"schema": "hermes-t1-execution-packet-v1", "case_id": "synthetic-os-isolation",
                "members": [{"path": name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
                            for name, raw in sorted(members.items())]}
    members["PACKET-MANIFEST.json"] = json.dumps(manifest, sort_keys=True).encode()
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, raw in sorted(members.items()):
            archive.writestr(ZipInfo(name), raw)
    return output.getvalue()


def _policy(interpreter, script, packet):
    runtime = Path(sys.base_prefix).resolve()
    public_runtime = (Path("/System"), Path("/usr/lib"), runtime)
    runtime_rules = " ".join(f"(subpath {json.dumps(str(path))})" for path in public_runtime)
    files = (interpreter, script, packet, Path("/dev/null"), Path("/dev/urandom"), Path("/dev/random"))
    literals = " ".join(f"(literal {json.dumps(str(path))})" for path in files)
    parents = sorted({ancestor for path in (*files, *public_runtime) for ancestor in path.parents})
    # The native loader reads the runtime ancestors themselves; grant the
    # directory literals without exposing any of their other descendants.
    directories = " ".join(f"(literal {json.dumps(str(path))})" for path in parents)
    return (
        "(version 1)\n(deny default)\n(deny network*)\n(allow process-fork)\n(allow sysctl-read)\n"
        f"(allow process-exec (literal {json.dumps(str(interpreter))}))\n"
        f"(allow file-map-executable {runtime_rules})\n"
        f"(allow file-read* {runtime_rules} {literals} {directories})\n"
    ).encode()


def _invoke(argv, root, *, pass_fds=()):
    run = subprocess.run(argv, cwd=root, env={"PATH": os.defpath, "LANG": "en_US.UTF-8", "TZ": "UTC"},
                         stdin=subprocess.DEVNULL, capture_output=True, close_fds=True, pass_fds=pass_fds,
                         timeout=14, check=False)
    if run.returncode or len(run.stdout) > 8192:
        raise ValueError("local confinement run did not produce a bounded readback")
    return json.loads(run.stdout)


def _require_proof(control, confined):
    keys = {"input_sha256_matches", "input_write_denied", "network_inbound_denied", "network_outbound_denied",
            "outside_fd_closed", "non_stdio_fds_closed", *(name + "_denied" for name in PROTECTED)}
    if (control != {"all_private_readable": True, "canary_fd_inherited": True}
            or set(confined) != {"worker", "child", "grandchild"}
            or any(set(facts) != keys or any(fact is not True for fact in facts.values()) for facts in confined.values())):
        raise ValueError("synthetic fixture or inherited kernel boundary did not verify")


def diagnose():
    if sys.platform != "darwin":
        raise ValueError("the O2 synthetic capability probe requires macOS")
    interpreter = Path(sys.base_prefix).resolve() / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    interpreter = interpreter.resolve(strict=True)
    archive = _zip_bytes()
    pin = sha256(archive).hexdigest()
    with TemporaryDirectory(prefix="o2-input-boundary-") as scratch:
        root = Path(scratch).resolve()
        public, private = root / "input", root / "private"
        public.mkdir(mode=0o700)
        private.mkdir(mode=0o700)
        for name in PROTECTED:
            fixture = private / name
            fixture.write_bytes(b"synthetic denial control\n")
            fixture.chmod(0o400)
        packet, script = public / "input.zip", public / "probe.py"
        packet.write_bytes(archive)
        packet.chmod(0o600)
        script.write_text(PROBE)
        script.chmod(0o400)
        policy = _policy(interpreter, script, packet)
        policy_path = root / "scope.sb"
        policy_path.write_bytes(policy)
        policy_path.chmod(0o400)
        with (private / "oracle").open("rb") as synthetic_canary:
            fd = fcntl.fcntl(synthetic_canary, fcntl.F_DUPFD, 143)
            try:
                command = [str(interpreter), "-I", "-B", "-S", str(script), str(fd), pin]
                control = _invoke(command + ["control"], root, pass_fds=(fd,))
                confined = _invoke([SANDBOX, "-f", str(policy_path), *command, "0"], root)
            finally:
                os.close(fd)
        _require_proof(control, confined)
    return {"synthetic_only": True, "field_custody_verified": False,
            "execution_zip_sha256": pin, "seatbelt_policy_sha256": sha256(policy).hexdigest(),
            "unrestricted_fixture_check": control, "confined": confined}


def main():
    if len(sys.argv) != 1:
        raise SystemExit("the synthetic O2 probe accepts no input paths")
    try:
        report = diagnose()
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        raise SystemExit("synthetic O2 confinement did not verify") from None
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
