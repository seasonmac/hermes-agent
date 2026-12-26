"""Offline browser evidence needs native files and on-disk output."""
from hashlib import sha256
from pathlib import Path

import pytest

from private_html_smoke import CHROME

pytestmark = pytest.mark.platforms("macos")


def require_chrome():
    if not Path(CHROME).is_file():
        pytest.skip("local Chrome required")


def test_real_browser_file_input_and_download_match_the_independent_byte_oracle(tmp_path):
    require_chrome()
    from browser_file_capability import prove

    short, long = b"tiny\r\n", b"another line\nsmoke-v1\n"
    expected = short + b"\0" + long
    proof = prove(tmp_path)
    assert proof["status"] == "passed"
    assert proof["browser"]["product"].startswith("Chrome/")
    assert [(row["bytes"], row["sha256"]) for row in proof["files"]] == [
        (len(short), sha256(short).hexdigest()), (len(long), sha256(long).hexdigest()),
    ]
    assert all(row["native_file_path_verified"] for row in proof["files"])
    assert proof["download"]["completed_event"]
    assert proof["download"]["artifact_frame_verified"]
    assert proof["download"]["disk_bytes"] == len(expected)
    assert proof["download"]["disk_sha256"] == sha256(expected).hexdigest()


def test_a_dom_success_message_without_a_real_download_fails(tmp_path, monkeypatch):
    require_chrome()
    import browser_file_capability as browser

    original = browser.ARTIFACT
    substitute = original.replace(b"link.click();", b"document.getElementById('status').textContent = 'downloaded';")
    assert original != substitute
    monkeypatch.setattr(browser, "ARTIFACT", substitute)
    monkeypatch.setattr(browser, "DOWNLOAD_TIMEOUT", 1)
    with pytest.raises(ValueError, match="download did not complete"):
        browser.prove(tmp_path)


def test_custody_reads_require_an_approved_regular_bounded_leaf(tmp_path):
    from browser_file_capability import MAX_FILE_BYTES, read_bound

    custody = tmp_path / "custody"
    custody.mkdir(mode=0o700)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"outside")
    allowed = {"case.txt"}
    with pytest.raises(ValueError, match="approved"):
        read_bound(custody, "../outside.txt", allowed)
    leaf = custody / "case.txt"
    leaf.symlink_to(outside)
    with pytest.raises(ValueError, match="regular"):
        read_bound(custody, leaf.name, allowed)
    leaf.unlink()
    leaf.write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    with pytest.raises(ValueError, match="byte limit"):
        read_bound(custody, leaf.name, allowed)
