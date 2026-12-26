"""Opt-in store promotion after a verified public install or access observation."""

import json
import re

from collab_runtime.native_review import _terminal
from collab_runtime.store import Rejected


PUBLICATION_FIELDS = ("candidate_sha256", "request_id", "native_id", "account", "channel", "scope", "public_version")
DISPATCHED = {"unknown", "submitted", "succeeded", "failed"}


def _block(reason):
    return {"state": "blocked", "reason": reason}


def _availability(db, mission, candidate, publication, observed):
    receipt = json.loads(publication["receipt"])
    version = receipt.get("public_version")
    if not isinstance(version, str) or not version.strip():
        return _block("published_version_required")
    if not observed:
        return _block("verified_store_availability_required")

    seq = db.execute(
        """SELECT MAX(seq) FROM journal WHERE mission=? AND subject=? AND event='external_action_observed'
           AND json_extract(details, '$.state')='succeeded'""",
        (mission, publication["id"]),
    ).fetchone()[0]
    registered = db.execute(
        """SELECT MIN(seq) FROM journal WHERE mission=? AND subject=? AND event='attempt_registered'""",
        (mission, observed),
    ).fetchone()[0]
    if seq is None or registered is None or registered <= seq:
        return _block("verified_store_availability_required")
    try:
        identity, result, payload = _terminal(db, mission, observed)
    except Rejected:
        return _block("verified_store_availability_required")

    subject = {field: receipt[field] for field in PUBLICATION_FIELDS}
    evidence, device = result.get("evidence_sha256"), result.get("device")
    if (identity["agent"] == candidate["developer"]
            or payload.get("store_availability") != subject
            or any(result.get(field) != value for field, value in subject.items())
            or result.get("verdict") != "PASS"
            or result.get("observation") not in ("installed", "accessed")
            or not isinstance(device, str) or not device.strip()
            or not isinstance(evidence, str) or not re.fullmatch(r"[a-f0-9]{64}", evidence)):
        return _block("verified_store_availability_required")
    return None


def promote_verified_store(gate, mission, checksum, availability_attempt, *, routes):
    """Require public availability for a new promotion. Delegate durable sends and recovery.

    The store receipt supplies public_version. After it succeeds, admit an
    independent native attempt with PUBLICATION_FIELDS in its store_availability
    payload. The terminal result echoes the fields and supplies PASS,
    installed/accessed, a device identifier, and the retained evidence digest.
    """
    with gate.kernel.store.transaction(write=False) as db:
        candidate = db.execute(
            "SELECT developer FROM release_candidates WHERE mission=? AND sha256=?",
            (mission, checksum),
        ).fetchone()
        if candidate is None:
            return _block("unknown_candidate")
        promotion = db.execute(
            "SELECT state FROM release_intents WHERE candidate=? AND action='promote'",
            (checksum,),
        ).fetchone()
        if promotion is None or promotion["state"] not in DISPATCHED:
            publication = db.execute(
                "SELECT id,receipt FROM release_intents WHERE candidate=? AND action='publish' AND state='succeeded'",
                (checksum,),
            ).fetchone()
            if publication is None:
                return _block("published_version_required")
            if blocked := _availability(db, mission, candidate, publication, availability_attempt):
                return blocked
    return gate.deliver(mission, checksum, action="promote", routes=routes)
