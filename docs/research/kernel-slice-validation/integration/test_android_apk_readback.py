"""Exercise cold Android artifact checks without a device or signing key."""

from hashlib import sha256
from pathlib import Path
import subprocess

import pytest


ORIGINAL = b"signed APK fixture"
PACKAGE = "local.hermes.signedprobe"
SIGNER_ONE = "1" * 64
SIGNER_TWO = "2" * 64
SIGNATURES = (
    "Verifies\nNumber of signers: 2\n"
    f"Signer #1 certificate SHA-256 digest: {SIGNER_ONE}\n"
    f"Signer #2 certificate SHA-256 digest: {SIGNER_TWO}\n"
)
BADGING = f"package: name='{PACKAGE}' versionCode='7' versionName='1.1'\n"


@pytest.fixture
def candidate(tmp_path):
    source = tmp_path / "original.apk"
    source.write_bytes(ORIGINAL)
    tools = tmp_path / "build-tools"
    java = tmp_path / "java-home"
    tools.mkdir()
    (java / "bin").mkdir(parents=True)
    for binary in (tools / "apksigner", tools / "aapt2", java / "bin" / "java"):
        binary.touch(mode=0o700)
    return source, dict(apk_sha256=sha256(ORIGINAL).hexdigest(), package=PACKAGE, version_code=7,
                        signer_sha256s=(SIGNER_TWO, SIGNER_ONE), build_tools=tools, java_home=java)


def verify(candidate, *, run, **changed):
    from android_apk_readback import verify_apk

    source, options = candidate
    return verify_apk(source, run=run, **(options | changed))


def fixture_tools(argv, **_kwargs):
    tool = Path(argv[0]).name
    args, stdout = {
        "apksigner": (["verify", "--verbose", "--print-certs"], SIGNATURES),
        "aapt2": (["dump", "badging"], BADGING),
    }[tool]
    assert argv[1:-1] == args
    return subprocess.CompletedProcess(argv, returncode=0, stdout=stdout, stderr="")


def test_both_sdk_tools_verify_one_snapshot_of_the_approved_bytes(candidate):
    source, options = candidate
    seen = []

    def inspect(argv, **kwargs):
        snapshot = Path(argv[-1])
        assert snapshot != source and snapshot.read_bytes() == ORIGINAL
        assert kwargs["env"]["JAVA_HOME"] == str(options["java_home"])
        seen.append(snapshot)
        return fixture_tools(argv, **kwargs)

    result = verify(candidate, run=inspect)
    assert seen[0] == seen[1] and len(seen) == 2 and not seen[0].exists()
    assert source.read_bytes() == ORIGINAL
    assert result == {
        "status": "artifact_verified", "apk_sha256": options["apk_sha256"], "package": PACKAGE,
        "version_code": 7, "signer_sha256s": [SIGNER_ONE, SIGNER_TWO],
        "device_verified": False, "distribution_verified": False,
    }


@pytest.mark.parametrize("changed,error", [
    ({"apk_sha256": "0" * 64}, "SHA-256"),
    ({"package": "local.hermes.other"}, "package"),
    ({"version_code": 8}, "versionCode"),
    ({"signer_sha256s": (SIGNER_ONE, "0" * 64)}, "signer"),
    ({"signer_sha256s": (SIGNER_ONE,)}, "signer"),
])
def test_mismatched_artifact_or_incomplete_signer_set_is_refused(candidate, changed, error):
    with pytest.raises(ValueError, match=error):
        verify(candidate, run=fixture_tools, **changed)


def test_different_bytes_cannot_reuse_identical_metadata(candidate):
    source, _ = candidate
    assert verify(candidate, run=fixture_tools)["status"] == "artifact_verified"
    source.write_bytes(ORIGINAL + b"appended")

    def unexpected_tool(*_args, **_kwargs):
        pytest.fail("a different APK reached metadata or signature verification")

    with pytest.raises(ValueError, match="SHA-256"):
        verify(candidate, run=unexpected_tool)


@pytest.mark.parametrize("defect", ["bad_signature", "ambiguous_signers", "ambiguous_package", "changed_snapshot"])
def test_failure_or_ambiguous_sdk_evidence_does_not_verify(candidate, defect):
    def bad_readback(argv, **kwargs):
        result = fixture_tools(argv, **kwargs)
        tool = Path(argv[0]).name
        if tool == "apksigner" and defect == "bad_signature":
            result.returncode = 1
        elif tool == "apksigner" and defect == "ambiguous_signers":
            result.stdout += f"Signer #1 certificate SHA-256 digest: {SIGNER_TWO}\n"
        elif tool == "aapt2" and defect == "ambiguous_package":
            result.stdout += BADGING
        elif tool == "aapt2" and defect == "changed_snapshot":
            path = Path(argv[-1])
            path.chmod(0o600)
            path.write_bytes(ORIGINAL + b"other")
        return result

    with pytest.raises(ValueError):
        verify(candidate, run=bad_readback)
