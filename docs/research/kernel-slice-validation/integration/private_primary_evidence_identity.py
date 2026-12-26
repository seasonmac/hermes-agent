"""Bind a public request page to its captured, self-identifying API document."""
from hashlib import sha256
import json
import re

from collab_runtime.store import digest
from private_evidence_handoff import exact_capture
from private_mission_transport import submission_receipt_digest


FLAG = "group_primary_evidence_identity_v1"
ISSUE = r"([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)"
WEB = re.compile(r"https://github\.com/" + ISSUE)
API = re.compile(r"https://api\.github\.com/repos/" + ISSUE)
MISMATCH = "GitHub issue evidence does not identify the exact frozen primary request"


def candidate(proposal, *, stack_question=False):
    """Select a cited API endpoint eligible for a byte check; URL shape alone grants no admission."""
    if stack_question:
        from private_stack_question_identity import candidate as question
        if selected := question(proposal):
            return selected
    primary = proposal.get("primary_request_url")
    sources = proposal.get("sources")
    if not isinstance(primary, str) or not isinstance(sources, list):
        return None
    match = WEB.fullmatch(primary) or API.fullmatch(primary)
    if not match or match[2] in (".", ".."):
        return None
    path = f"{match[1]}/{match[2]}/issues/{match[3]}"
    api = "https://api.github.com/repos/" + path
    if api in sources:
        return api, "https://github.com/" + path, match[3]
    return None


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError(MISMATCH)
    return fields


def source_receipts(state, original, handoff):
    if handoff is None:
        return [original]
    receipt = json.loads((state / "receipts" / (digest(handoff["recheck_attempt"]) + ".json")).read_bytes())
    if submission_receipt_digest(receipt) != handoff["recheck_receipt_sha256"]:
        raise ValueError("source recheck receipt differs from its verified handoff")
    return [original, receipt]


def verified(proposal, source_bytes, *, receipts=None, frozen_sources=None, stack_question=False):
    selected = candidate(proposal, stack_question=stack_question)
    if selected is None:
        return None
    url, web, number = selected
    question = stack_question and url.startswith("https://api.stackexchange.com/")
    reason = MISMATCH
    if question:
        from private_stack_question_identity import MISMATCH as reason, matches
    raw = source_bytes.get(url)
    if not isinstance(raw, bytes) or not raw:
        raise ValueError(reason)
    pin = sha256(raw).hexdigest()
    if receipts is not None and not any(
        exact_capture(cap) and cap["url"] == url and cap["sha256"] == pin and cap["bytes"] == len(raw)
        for receipt in receipts for cap in receipt["captures"]
    ):
        raise ValueError(reason)
    if frozen_sources is not None and not any(
        s["url"] == url and s["sha256"] == pin and s["length"] == len(raw) for s in frozen_sources
    ):
        raise ValueError(reason)
    try:
        data = json.loads(raw, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise ValueError(reason) from None
    if question:
        if not matches(data, url, web, number):
            raise ValueError(reason)
    elif (not isinstance(data, dict) or data.get("url") != url or data.get("html_url") != web
            or type(data.get("number")) is not int or str(data["number"]) != number
            or ("repository_url" in data and data["repository_url"] != url.rsplit("/issues/", 1)[0])
            or "pull_request" in data):
        raise ValueError(reason)
    return dict(primary_request_url=proposal["primary_request_url"], source_url=url, sha256=pin)
