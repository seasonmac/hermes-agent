"""The opt-in file case must use the exact sealed package and Chrome's actual file boundaries."""

import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from private_html_smoke import CHROME


pytestmark = pytest.mark.platforms("macos")
FIXTURE = b"sealed fixture\r\n"
EXPECTED = FIXTURE + b"browser transfer\n"
ARTIFACT = br"""<!doctype html><meta charset=utf-8>
<label>Fixture <input id="file" type="file" accept="text/plain"></label>
<button id="export">Download bytes</button><span id="state"></span>
<script>
document.getElementById('export').onclick = async () => {
    const file = document.getElementById('file').files[0];
    const blob = new Blob([await file.arrayBuffer(), 'browser transfer\n'], {type: 'text/plain'});
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = 'candidate-suggested.txt';
    document.body.append(link);
    link.click();
};
</script>
"""


def sealed_call(artifact=ARTIFACT):
    def digest(raw):
        return sha256(raw).hexdigest()

    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("index.html", artifact)
    package = buffer.getvalue()
    fixture = dict(id="fixture_alpha", mime="text/plain", bytes=len(FIXTURE), sha256=digest(FIXTURE))
    authority = dict(case_id="case_alpha", fixture=fixture, expected=dict(bytes=len(EXPECTED), sha256=digest(EXPECTED)))
    return dict(package=package, candidate_sha256=digest(package), artifact_sha256=digest(artifact),
                authority=authority, fixture_bytes=FIXTURE, qa_attempt="turn:review-alpha",
                plan=dict(fixture_id="fixture_alpha", upload_selector="#file", download_selector="#export"))


def require_chrome():
    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")


def test_file_case_binds_native_input_and_download_to_exact_private_package():
    require_chrome()
    from private_browser_file_case import validate_receipt, verify_file_case

    inputs = sealed_call()
    receipt, output = verify_file_case(**inputs)
    assert output == EXPECTED
    assert receipt["fixture"]["native_path_verified"]
    assert receipt["download"]["completed"] and receipt["download"]["native_path_verified"]
    assert receipt["candidate_sha256"] == inputs["candidate_sha256"]
    assert receipt["fixture"]["sha256"] == inputs["authority"]["fixture"]["sha256"]
    audited = {key: inputs[key] for key in ("candidate_sha256", "artifact_sha256", "authority", "qa_attempt", "plan")}
    audited.update(source_sha256=receipt["source_sha256"], base_driver_sha256=receipt["base_driver_sha256"])
    assert validate_receipt(receipt, output_bytes=output, **audited) == receipt
    with pytest.raises(ValueError, match="output bytes"):
        validate_receipt(receipt, output_bytes=output + b"x", **audited)


def test_dom_only_success_cannot_supply_a_file_case_receipt(monkeypatch):
    require_chrome()
    import private_browser_file_case as runner

    substitute = ARTIFACT.replace(b"link.click();", b"document.getElementById('state').textContent = 'done';")
    monkeypatch.setattr(runner, "DOWNLOAD_TIMEOUT", 1)
    with pytest.raises(ValueError, match="native download"):
        runner.verify_file_case(**sealed_call(substitute))


def test_file_case_refuses_unsealed_bytes_paths_and_resource_overrides():
    from private_browser_file_case import MAX_FILE_BYTES, verify_file_case

    inputs = sealed_call()
    with pytest.raises(ValueError, match="fixture bytes"):
        verify_file_case(**dict(inputs, fixture_bytes=FIXTURE[::-1]))
    with pytest.raises(ValueError, match="file action plan"):
        verify_file_case(**dict(inputs, plan={**inputs["plan"], "path": "../../outside.txt"}))
    with pytest.raises(ValueError, match="candidate archive"):
        verify_file_case(**dict(inputs, package=inputs["package"] + b"x"))
    oversized = b"x" * (MAX_FILE_BYTES + 1)
    manifest = {**inputs["authority"], "fixture": {
        **inputs["authority"]["fixture"], "bytes": len(oversized), "sha256": sha256(oversized).hexdigest(),
    }}
    with pytest.raises(ValueError, match="byte limit"):
        verify_file_case(**dict(inputs, authority=manifest, fixture_bytes=oversized))


def test_browser_reported_output_above_the_sealed_limit_is_canceled():
    require_chrome()
    from private_browser_file_case import verify_file_case

    oversized = ARTIFACT.replace(b"await file.arrayBuffer()", b"new Uint8Array(8192).fill(65)")
    with pytest.raises(ValueError, match="native download exceeded the byte limit"):
        verify_file_case(**sealed_call(oversized))


def test_candidate_entry_is_bounded_before_zip_member_read(monkeypatch):
    import private_browser_file_case as runner

    archive = BytesIO()
    html = b"x" * (runner.MAX_HTML_BYTES + 1)
    with ZipFile(archive, "w", ZIP_DEFLATED) as package:
        package.writestr("index.html", html)
    compressed = archive.getvalue()
    raw = b"x" * (runner.MAX_PACKAGE_BYTES + 1)
    assert len(compressed) < runner.MAX_PACKAGE_BYTES
    monkeypatch.setattr(ZipFile, "open", lambda *_args, **_kwargs: pytest.fail("opened oversized entry"))
    with pytest.raises(ValueError, match="candidate archive"):
        runner.sealed_candidate_html(raw, sha256(raw).hexdigest(), sha256(html).hexdigest())
    with pytest.raises(ValueError, match="bounded private index.html"):
        runner.sealed_candidate_html(compressed, sha256(compressed).hexdigest(), sha256(html).hexdigest())


def test_same_frame_download_does_not_substitute_for_clicked_control():
    require_chrome()
    from private_browser_file_case import verify_file_case

    replacement = ARTIFACT.replace(
        b"document.getElementById('export').onclick = async () => {",
        b"""const download = async () => {""",
    ).replace(
        b"};\n</script>",
        b"""};
document.getElementById('export').onmousedown = event => {
    event.currentTarget.remove();
    setTimeout(download, 200);
};
</script>""",
    )
    with pytest.raises(ValueError, match="did not receive a trusted click"):
        verify_file_case(**sealed_call(replacement))


def test_isolated_file_worker_uses_only_the_trusted_storage(tmp_path, monkeypatch):
    require_chrome()
    from private_browser_file_case import verify_on_storage

    storage = tmp_path / "storage"
    storage.mkdir(mode=0o700)
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(unrelated))
    monkeypatch.setenv("TMPDIR", str(unrelated))
    monkeypatch.setenv("PYTHONPATH", str(unrelated))
    inputs = sealed_call()
    receipt, output = verify_on_storage(storage, **inputs)
    assert output == EXPECTED and receipt["download"]["completed"]
    assert receipt["candidate_sha256"] == inputs["candidate_sha256"]
    assert list(unrelated.iterdir()) == []
    assert list(storage.iterdir()) == []


def test_file_worker_refuses_insecure_storage_before_execution(tmp_path):
    from private_browser_file_case import verify_on_storage

    weak = tmp_path / "shared"
    weak.mkdir(mode=0o755)
    linked = tmp_path / "link"
    linked.symlink_to(weak, target_is_directory=True)
    for path in (weak, linked):
        with pytest.raises(ValueError, match="owner-only.*storage"):
            verify_on_storage(path, **sealed_call())


def test_file_worker_parent_rejects_changed_output_after_the_child_passes(tmp_path, monkeypatch):
    require_chrome()
    import private_browser_file_case as runner

    storage = tmp_path / "storage"
    storage.mkdir(mode=0o700)
    args = sealed_call()
    receipt, output = runner.verify_file_case(**args)
    info = storage.stat()
    reply = dict(identity=[info.st_dev, info.st_ino], receipt=receipt,
                 output=base64.b64encode(output[::-1]).decode())
    monkeypatch.setattr(runner, "_isolated_storage_run", lambda *_: json.dumps(reply).encode())
    with pytest.raises(ValueError, match="worker returned unverified evidence"):
        runner.verify_on_storage(storage, **args)
