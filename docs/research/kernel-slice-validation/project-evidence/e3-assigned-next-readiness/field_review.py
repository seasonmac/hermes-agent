"""Verify an original signed field release before collecting author excerpts."""

from contextlib import closing, nullcontext
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
from zipfile import BadZipFile

from field_score import _pinned_bytes, _window_ledgers, capture_and_score


def _state_files(root, state, folder, inventory):
    selected = {}
    for name, pin in inventory.items():
        relative = PurePosixPath(name)
        if relative.is_relative_to(folder):
            leaf = relative.relative_to(folder)
            if relative.as_posix() != name or ".." in leaf.parts or not (root / relative).resolve().is_relative_to(root):
                raise ValueError("archived release evidence is outside its original window")
            selected[leaf.as_posix()] = pin
    if not {"mission.sqlite", "contract.json"} <= selected.keys():
        raise ValueError("missing original release ledger or contract")
    actual = set()
    for path in state.rglob("*"):
        if path.is_symlink() or (path.is_file() and path.name.endswith(("-wal", "-journal"))):
            raise ValueError("original release state is not a settled snapshot")
        if path.is_file() and not path.name.endswith("-shm"):
            actual.add(path.relative_to(state).as_posix())
    if actual != selected.keys():
        raise ValueError("retained original state differs from its archived inventory")
    for name, pin in selected.items():
        _pinned_bytes(root / folder / name, pin)
        _pinned_bytes(state / name, pin)
    return selected


def _admission_reviewer(db, child, revision, author):
    from collab_runtime.native_review import _terminal

    attempt, seq = db.execute(
        """SELECT a.attempt,j.seq FROM private_admission_checks a
           JOIN journal j ON j.mission=a.mission AND j.subject=a.attempt
           WHERE a.mission=? AND a.revision=? AND a.outcome='verified'
             AND j.event='private_development_coverage_checked'""", (child, revision),
    ).fetchone()
    first, = db.execute(
        """SELECT min(j.seq) FROM native_development_attempts a
           JOIN journal j ON j.mission=a.mission AND j.subject=a.attempt
           WHERE a.mission=?""", (child,),
    ).fetchone()
    reviewer, _, _ = _terminal(db, child, attempt)
    if first is None or not seq < first or reviewer["agent"] == author:
        raise ValueError("independent challenge lacks original prebuild custody")
    return reviewer


def _scoring_inputs(db, *, candidate, reviewer, package, challenge, assessment):
    from private_file_acceptance import _actor_boundary, _sealed_cases

    if "file_condition" not in challenge:
        return {"challenge": challenge}
    condition = challenge["file_condition"]
    actor, cases, commitment = _sealed_cases(db, candidate["mission"], candidate["revision"])
    proof = assessment["file_evidence"]
    selected = {name: item for name, item in cases.items() if item["condition"] == condition}
    assertion = assessment["demand_alignment"]["assertion"]
    if (proof["candidate_sha256"] != package or proof["status"] != "passed"
            or proof["reviewer"] != reviewer["agent"] or _actor_boundary(actor) != _actor_boundary(reviewer)
            or proof["commitment"] != commitment or set(cases) != set(proof["cases"])
            or len(selected) != 2 or assertion not in {"file:" + name for name in selected}
            or any(proof["cases"][name]["condition"] != condition
                   or item["authority"]["fixture"]["mime"] != "text/plain"
                   for name, item in selected.items())):
        raise ValueError("signed release does not carry the two independently sealed text cases")
    return {"sealed_inputs": tuple(item["input"] for item in selected.values())}


def review_field_release(archive_root, inventory_path, *, inventory_sha256, window_mission,
                         candidate_ledger, original_state, package_sha256, trusted_public_key,
                         envelope, authorized_routes, excerpt_directory, capture_directory=None):
    """Cold-read the original release, then score its verified challenge.

    Use the caller's previously trusted signing key and route objects. The
    original state retains the recorded absolute paths used by browser
    receipts. Its complete subtree must match the independently sealed archive.
    """
    from collab_runtime.native_review import _terminal
    from collab_runtime.store import Rejected, digest
    from private_acceptance_coverage import incomplete, release_evidence
    from private_demand_alignment import admitted_challenge
    from private_file_acceptance import _actor_boundary
    from private_mission_portfolio import locked
    from private_release_channel import approved_package, verify_envelope

    try:
        root = Path(archive_root).resolve(strict=True)
        inventory = json.loads(_pinned_bytes(Path(inventory_path), inventory_sha256))
        if candidate_ledger not in _window_ledgers(root, inventory, window_mission):
            raise ValueError("release does not belong to the original window")
        folder = PurePosixPath(candidate_ledger).parent
        state = Path(original_state).resolve(strict=True)
        if state.name != folder.name or not re.fullmatch(r"[0-9a-f]{64}", package_sha256):
            raise ValueError("invalid original release location or package")
        lock = state / "runner.lock"
        lock_pin = inventory.get((folder / lock.name).as_posix())
        if lock_pin is not None:
            _pinned_bytes(lock, lock_pin)
        guard = locked(lock, False) if lock_pin is not None else nullcontext()
        with guard:
            pinned = _state_files(root, state, folder, inventory)
            package_leaf = "packages/" + package_sha256 + ".zip"
            raw = _pinned_bytes(root / folder / package_leaf, pinned[package_leaf])
            descriptor = verify_envelope(trusted_public_key, envelope, raw)
            if descriptor["package_sha256"] != package_sha256:
                raise ValueError("signature belongs to a different field package")
            approved, proof = approved_package(state, package_sha256)
            if approved != raw or descriptor["acceptance"] != proof:
                raise ValueError("signature differs from the original independent release approval")

            with closing(sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                candidate = db.execute(
                    "SELECT * FROM release_candidates WHERE sha256=?", (package_sha256,),
                ).fetchone()
                child, revision, author = candidate["mission"], candidate["revision"], candidate["developer"]
                attempt, decision = db.execute(
                    "SELECT attempt,decision FROM release_acceptance WHERE candidate=?", (package_sha256,),
                ).fetchone()
                if (candidate["bundle"] != raw or descriptor["product"] != child or descriptor["revision"] != revision
                        or proof != {"qa_mission": child, "qa_receipt_sha256": digest(json.loads(decision))}):
                    raise ValueError("signature differs from its candidate revision or recorded acceptance")
                admission = admitted_challenge(db, child, revision)
                if not admission or admission["verified"] is not True:
                    raise ValueError("release has no verified original independent challenge")
                assessment = release_evidence(state, db, child, package_sha256, attempt)
                demand = assessment["demand_alignment"]
                if incomplete(assessment) or demand["verified"] is not True or demand["admission_sha256"] != digest(admission):
                    raise ValueError("same-package release did not pass the original independent challenge")
                reviewer = _admission_reviewer(db, child, revision, author)
                final, _, request = _terminal(db, child, attempt)
                peer, _, _ = _terminal(db, child, request["independent_browser"]["attempt"])
                if _actor_boundary(reviewer) != _actor_boundary(final) or _actor_boundary(reviewer) != _actor_boundary(peer):
                    raise ValueError("release review differs from the original independent reviewer")
                criteria = _scoring_inputs(db, candidate=candidate, reviewer=reviewer, package=package_sha256,
                                           challenge=admission["challenge"], assessment=assessment)
            _state_files(root, state, folder, inventory)
    except (OSError, sqlite3.Error, BadZipFile, KeyError, TypeError, AttributeError, Rejected) as error:
        raise ValueError("missing or invalid original signed field release evidence") from error

    artifact_sha256 = descriptor["members"]["index.html"]
    verified = capture_and_score(
        root, inventory_path, inventory_sha256=inventory_sha256, window_mission=window_mission,
        candidate_ledger=candidate_ledger, child=child, package_sha256=package_sha256,
        artifact_sha256=artifact_sha256, approved_bytes=raw, authorized_routes=authorized_routes,
        excerpt_directory=excerpt_directory, capture_directory=capture_directory, **criteria,
    )
    return {"verified": verified, "child": child, "revision": revision,
            "developer": author, "reviewer": reviewer["agent"], "package_sha256": package_sha256,
            "artifact_sha256": artifact_sha256, "challenge_sha256": digest(admission["challenge"]),
            "browser_receipt_sha256": demand["receipt_sha256"],
            "proof_mode": "native_file" if "sealed_inputs" in criteria else "dom"}
