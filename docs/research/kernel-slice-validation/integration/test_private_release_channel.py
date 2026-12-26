import io
import sqlite3
import zipfile

import pytest

from collab_runtime.store import canonical
from private_release_channel import (
    Channel, fingerprint, handoff, make_key, verify_envelope,
)


def package(label):
    html = ("<!doctype html><title>" + label + "</title>").encode()
    manifest = dict(mission="test-product", revision=label, artifact_sha256=fingerprint(html))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, value in {"index.html": html, "manifest.json": canonical(manifest),
                            "release-notes.md": label, "announcement.md": "Draft " + label}.items():
            archive.writestr(name, value)
    return stream.getvalue()


def test_private_channel_signs_fixed_bytes_rolls_back_and_keeps_duplicate_stage_withdrawn(tmp_path, monkeypatch):
    home, key = tmp_path / "private", tmp_path / "key"
    public = make_key(key)
    channel = Channel({"directory": str(home), "signing_key": str(key)})
    packages = {fingerprint(raw): raw for raw in (package("first"), package("second"))}
    def approve(state, pin):
        return packages[pin], {"qa_receipt_sha256": "1" * 64}
    monkeypatch.setattr("private_release_channel.approved_package", approve)
    first, second = packages
    r1 = channel.stage(tmp_path, first)
    r2 = channel.stage(tmp_path, second)
    assert channel.stage(tmp_path, second) == r2
    envelope, content = channel.current("test-product")
    assert verify_envelope(public, envelope, content)["package_sha256"] == second
    with pytest.raises(ValueError):
        verify_envelope(public, envelope, packages[first])
    with pytest.raises(ValueError, match="active"):
        channel.rollback(first)
    feedback = channel.feedback(second, "test-event", "Offline QA exercised rollback.")
    assert channel.feedback(second, "test-event", "Offline QA exercised rollback.") == feedback
    assert channel.feedback_for(second) == [feedback] and channel.feedback_for(first) == []
    with pytest.raises(ValueError, match="different"):
        channel.feedback(second, "test-event", "Other text")
    undo = channel.rollback(second)
    assert channel.rollback(second) == undo and undo["restored"] == first
    assert channel.stage(tmp_path, second) == r2 and channel.current("test-product")[1] == packages[first]
    assert channel.rollback(first)["restored"] is None and channel.current("test-product") is None
    assert channel.stage(tmp_path, first) == r1 and channel.current("test-product") is None
    with sqlite3.connect(home / "channel.sqlite") as db:
        assert db.execute("SELECT action,count(*) FROM events GROUP BY action ORDER BY action").fetchall() == [
            ("feedback", 1), ("rollback", 2), ("stage", 2)]
    with pytest.raises(FileExistsError):
        make_key(key)


def test_held_and_stopped_results_do_not_reach_private_channel(tmp_path):
    config = {"private_release_channel": {"directory": str(tmp_path / "stage"),
                                         "signing_key": str(tmp_path / "key")}}
    make_key(tmp_path / "key")
    observed = {"projects": [{"candidate": {"sha256": "a"*64}, "release_acceptance": {"verdict": "HOLD"}}],
                "stop_challenge": {"status": "independent_challenger_upheld_stop"}}
    assert handoff(config, tmp_path, observed)["private_staging"] == []
    assert not (tmp_path / "stage" / "channel.sqlite").exists()
