"""The field observer receives scoring inputs only from a verified release."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3

import pytest


@pytest.fixture
def review(monkeypatch):
    path = Path(__file__).resolve()
    monkeypatch.syspath_prepend(str(path.parents[2] / "integration"))
    monkeypatch.syspath_prepend(str(path.parents[6] / "collaboration-runtime" / "src"))
    import field_review

    return field_review


def _seal(archive, state, inventory):
    target = archive / state.name
    shutil.copytree(state, target, dirs_exist_ok=True)
    raw = json.dumps({p.relative_to(archive).as_posix(): sha256(p.read_bytes()).hexdigest()
                      for p in archive.rglob("*") if p.is_file()}, sort_keys=True).encode()
    inventory.write_bytes(raw)
    return sha256(raw).hexdigest()


def _bounds(tmp_path, state, package_sha256, public, envelope):
    archive = tmp_path / "private-runs"
    inventory = tmp_path / "private-run-contents.json"
    return {"archive_root": archive, "inventory_path": inventory,
            "inventory_sha256": _seal(archive, state, inventory),
            "window_mission": state.name, "candidate_ledger": state.name + "/mission.sqlite",
            "original_state": state, "package_sha256": package_sha256,
            "trusted_public_key": public, "envelope": envelope,
            "authorized_routes": {}, "excerpt_directory": tmp_path / "sealed-excerpts"}


@pytest.mark.platforms("macos")
def test_terminal_controller_release_supplies_the_held_out_cases(review, tmp_path, monkeypatch, capsys):
    from collab_runtime.store import canonical, digest
    from test_private_file_acceptance import test_normal_project_releases_only_the_exact_held_out_file_bytes

    state = tmp_path / "field-original"
    state.mkdir()
    with monkeypatch.context() as native:
        test_normal_project_releases_only_the_exact_held_out_file_bytes(state, native, capsys, "valid")

    with closing(sqlite3.connect(state / "staging" / "channel.sqlite")) as db:
        package, envelope = db.execute("SELECT pin,envelope FROM releases").fetchone()
        public, = db.execute("SELECT public FROM signer").fetchone()
    custody = _bounds(tmp_path, state, package, public, json.loads(envelope))
    observed = []

    def local_score(*args, **kwargs):
        observed.append(kwargs)
        return True

    with monkeypatch.context() as scoring:
        scoring.setattr(review, "capture_and_score", local_score)
        result = review.review_field_release(**custody)
        original_envelope = custody["envelope"]
        with pytest.raises(ValueError, match="signature"):
            review.review_field_release(**dict(custody, envelope=dict(
                original_envelope, signature="0" * len(original_envelope["signature"]),
            )))
        with pytest.raises(ValueError):
            review.review_field_release(**dict(custody, envelope={"descriptor": original_envelope["descriptor"]}))
    assert result["verified"] is True and result["package_sha256"] == package
    assert result["proof_mode"] == "native_file" and result["reviewer"] != result["developer"]
    invocation, = observed
    assert "challenge" not in invocation
    assert set(invocation["sealed_inputs"]) == {b"once water\n", "Deux lignes\né".encode()}

    # The normal controller fixture omits native public wire fields that scoring requires.
    with pytest.raises(ValueError, match="original field scoring custody") as missing_wire:
        review.review_field_release(**custody)
    assert isinstance(missing_wire.value.__cause__, KeyError)
    assert missing_wire.value.__cause__.args[0] in {"mode", "fingerprint"}

    with closing(sqlite3.connect(state / "mission.sqlite")) as db, db:
        attempt, raw = db.execute(
            "SELECT a.id,a.payload FROM attempts a JOIN release_acceptance r ON a.id=r.attempt",
        ).fetchone()
        payload = json.loads(raw)
        payload["demand_challenge"]["challenge"]["file_condition"] = 2
        db.execute("UPDATE attempts SET payload=?,payload_hash=? WHERE id=?",
                   (canonical(payload), digest(payload), attempt))
    custody["inventory_sha256"] = _seal(custody["archive_root"], state, custody["inventory_path"])
    with monkeypatch.context() as scoring:
        scoring.setattr(review, "capture_and_score", local_score)
        with pytest.raises(ValueError):
            review.review_field_release(**custody)
    assert observed == [invocation]


@pytest.mark.parametrize("damage", ["unsigned", "signature", "original_contract"])
def test_untrusted_package_or_unpinned_original_never_scores(review, tmp_path, monkeypatch, damage):
    from collab_runtime.store import canonical
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from private_release_channel import describe
    from test_field_score import _proof

    fixture = _proof(tmp_path / "source", signed=True)
    state = tmp_path / "field-original"
    shutil.copytree(fixture["archive_root"] / "A", state)
    (state / "runner.lock").touch()
    (state / "packages").mkdir()
    package, bundle = fixture["package_sha256"], fixture["approved_bytes"]
    (state / "packages" / (package + ".zip")).write_bytes(bundle)
    key = Ed25519PrivateKey.generate()
    descriptor = describe(bundle, {"qa_mission": "A.1", "qa_receipt_sha256": "a" * 64})
    signature = key.sign(canonical(descriptor).encode()).hex()
    envelope = {"descriptor": descriptor, "signature": signature}
    if damage == "unsigned":
        envelope.pop("signature")
    if damage == "signature":
        envelope["signature"] = "0" * len(signature)
    custody = _bounds(tmp_path, state, package, key.public_key().public_bytes_raw().hex(), envelope)
    if damage == "original_contract":
        original = state / "contract.json"
        original.write_bytes(original.read_bytes() + b" ")

    def unexpected(*args, **kwargs):
        pytest.fail("untrusted evidence reached scoring and route collection")

    monkeypatch.setattr(review, "capture_and_score", unexpected)
    with pytest.raises(ValueError):
        review.review_field_release(**custody)
