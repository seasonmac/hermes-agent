"""Verify one exact signed APK offline with the operator-selected Android SDK."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory


_PIN = re.compile(r"[0-9a-f]{64}")
_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
_BADGING = re.compile(r"package: name='([^']+)' versionCode='([0-9]+)'(?: .*)?")
_NUMBER_OF_SIGNERS = re.compile(r"Number of signers: ([1-9][0-9]*)")
_CERTIFICATE = re.compile(r"Signer #([1-9][0-9]*) certificate SHA-256 digest: ([0-9a-f]{64})")


def _pin(value):
    return isinstance(value, str) and _PIN.fullmatch(value) is not None


def _tool_stdout(argv, env, run):
    try:
        result = run(argv, env=env, capture_output=True, check=False, text=True, encoding="utf-8", timeout=60)
    except (OSError, subprocess.SubprocessError, UnicodeError) as error:
        raise ValueError(f"{Path(argv[0]).name} could not verify the APK snapshot") from error
    if result.returncode != 0 or not isinstance(result.stdout, str):
        raise ValueError(f"{Path(argv[0]).name} refused the APK snapshot")
    return result.stdout


def _signers(output):
    lines = output.splitlines()
    counts = [_NUMBER_OF_SIGNERS.fullmatch(line) for line in lines if line.startswith("Number of signers:")]
    if lines.count("Verifies") != 1 or len(counts) != 1 or counts[0] is None:
        raise ValueError("apksigner did not report one verified signer inventory")
    certificates = {}
    for line in lines:
        if not line.startswith("Signer #") or " certificate SHA-256 digest:" not in line:
            continue
        match = _CERTIFICATE.fullmatch(line)
        if match is None or int(match[1]) in certificates:
            raise ValueError("apksigner reported an invalid or duplicate signer certificate")
        certificates[int(match[1])] = match[2]
    count = int(counts[0][1])
    if (len(certificates) != count or sorted(certificates) != list(range(1, count + 1))
            or len(set(certificates.values())) != count):
        raise ValueError("apksigner did not report the complete distinct signer set")
    return sorted(certificates.values())


def _package_version(output):
    lines = [line for line in output.splitlines() if line.startswith("package:")]
    match = _BADGING.fullmatch(lines[0]) if len(lines) == 1 else None
    if match is None:
        raise ValueError("aapt2 did not report a unique APK package and versionCode")
    return match[1], int(match[2])


def _check_bytes(path, expected):
    with path.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != expected:
            raise ValueError("APK snapshot differs from the approved SHA-256")


def verify_apk(apk, *, apk_sha256, package, version_code, signer_sha256s,
               build_tools, java_home, run=subprocess.run):
    """Check exact artifact bytes, package, version code and full signer set."""
    if not _pin(apk_sha256):
        raise ValueError("expected the approved APK SHA-256")
    if (not isinstance(package, str) or _PACKAGE.fullmatch(package) is None
            or type(version_code) is not int or version_code <= 0):
        raise ValueError("expected the approved Android package and positive versionCode")
    if (not isinstance(signer_sha256s, (tuple, list, set, frozenset)) or not signer_sha256s
            or not all(map(_pin, signer_sha256s)) or len(set(signer_sha256s)) != len(signer_sha256s)):
        raise ValueError("expected the complete approved set of distinct signer certificate SHA-256 values")
    apk, build_tools, java_home = Path(apk), Path(build_tools), Path(java_home)
    apksigner, aapt2, java = build_tools / "apksigner", build_tools / "aapt2", java_home / "bin" / "java"
    if not all(path.is_absolute() and path.is_file() and os.access(path, os.X_OK) for path in (apksigner, aapt2, java)):
        raise ValueError("provide absolute paths to the existing SDK build-tools and Java home")
    if not apk.is_file():
        raise ValueError("expected an existing APK file")

    with TemporaryDirectory(prefix="hermes-android-apk-") as folder:
        snapshot = Path(folder) / "candidate.apk"
        copyfile(apk, snapshot)
        snapshot.chmod(0o400)
        _check_bytes(snapshot, apk_sha256)
        env = {"JAVA_HOME": str(java_home), "HOME": folder, "PATH": os.defpath, "LC_ALL": "C"}
        signers = _signers(_tool_stdout([str(apksigner), "verify", "--verbose", "--print-certs", str(snapshot)], env, run))
        _check_bytes(snapshot, apk_sha256)
        if signers != sorted(signer_sha256s):
            raise ValueError("APK signer certificate set differs from the approved set")
        observed_package, observed_version = _package_version(
            _tool_stdout([str(aapt2), "dump", "badging", str(snapshot)], env, run)
        )
        _check_bytes(snapshot, apk_sha256)
        if observed_package != package:
            raise ValueError("APK package differs from the approved package")
        if observed_version != version_code:
            raise ValueError("APK versionCode differs from the approved versionCode")

    return {"status": "artifact_verified", "apk_sha256": apk_sha256, "package": package,
            "version_code": version_code, "signer_sha256s": signers,
            "device_verified": False, "distribution_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--apk-sha256", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--version-code", type=int, required=True)
    parser.add_argument("--signer-sha256", dest="signer_sha256s", action="append", required=True)
    parser.add_argument("--build-tools", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, required=True)
    try:
        result = verify_apk(**vars(parser.parse_args()))
    except (ValueError, OSError) as error:
        parser.exit(1, f"Android artifact readback failed: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
