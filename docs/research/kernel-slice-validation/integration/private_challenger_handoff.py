"""Carry the bounded observations of an independent stop challenger into the next authorized round."""
from contextlib import closing
from hashlib import sha256
import json
from urllib.parse import urlsplit

from collab_runtime.native_results import goal_result
from collab_runtime.native_review import _terminal
from collab_runtime.store import digest
from private_evidence_handoff import exact_capture
from private_group_reference import source_db
from private_mission_transport import submission_receipt_digest, validate_receipt
from private_parent_sources import index_record_links, source_view

FLAG = "group_citation_handoff_v1"


def scoped_captures(config, inputs, captures, read):
    """Follow only current parent reads, or links displayed by a configured index in this peer's own turn."""
    indexes = {s["url"] for s in config["public_request_channels"]}
    origins = {urlsplit(url).netloc for url in indexes}
    allowed = set(indexes)
    for cap in inputs.get("parent_source_evidence", {}).get("captures", []):
        if exact_capture(cap) and urlsplit(cap["url"]).netloc in origins:
            allowed.add(cap["url"])
            if cap["url"] in indexes:
                allowed.update(cap.get("record_links", []))
    result = []
    for cap in captures:
        url = cap.get("requested_url")
        if not isinstance(url, str) or not url.startswith("https://") or urlsplit(url).netloc not in origins:
            continue
        # Numbered GitHub records can open the linked comments with a bounded paging query.
        parts = urlsplit(url)
        comments = parts.netloc == "api.github.com" and parts.path.endswith("/comments") and not parts.fragment
        if url not in allowed and not (comments and url.split("?",1)[0] in allowed):
            continue
        if cap.get("url", url) != url:
            continue
        result.append(cap)
        if url in indexes and exact_capture(cap):
            raw = read(cap)
            if raw is not None:
                if len(raw) != cap["bytes"] or sha256(raw).hexdigest() != cap["sha256"]:
                    raise ValueError("challenger index bytes differ from its receipt")
                allowed.update(index_record_links(cap, raw))
    return result


def stop_options(payload):
    examples = payload["stop_response_examples"]
    options = {"stop_this_investigation": examples["stop_this_investigation"]}
    captures = payload["parent_source_evidence"]["captures"]
    if any(exact_capture(cap) and cap.get("excerpt") for cap in captures):
        options["end_group_if_supported"] = examples["end_group_if_supported"]
    if any(cap.get("error") or isinstance(cap.get("status"), int) and cap["status"] >= 400 for cap in captures):
        options["end_group_if_unavailable"] = examples["end_group_if_unavailable"]
    limits = payload["worker_limits"]
    shapes = limits["final_shapes"]
    if len(options) == 1:
        shapes = [s for s in shapes if "stop_basis" not in s]
        instruction = ("This parent's current handoff supplies no eligible whole-group stop witness. "
                       "You may research independently or stop this investigation with stop_reason alone.")
    else:
        instruction = ("For a whole-group stop cite only an eligible current parent's capture. Copy one continuous "
                       "literal excerpt as displayed; do not splice sentences with ellipses. If your finding rests on "
                       "your own reads, return a local stop_reason explaining the findings and their limits.")
    return dict(payload, stop_response_examples=options, worker_limits=dict(limits, final_shapes=shapes),
                response_contract=payload["response_contract"]+" "+instruction)


def capture_view(cap, indexes, read):
    """Render only source material captured by this specific peer, under its recorded presentation."""
    view = {k:cap[k] for k in ("requested_url", "url", "sha256", "bytes", "status", "error", "truncated") if k in cap}
    view["role"] = "discovery_index" if cap.get("requested_url") in indexes else "other_read"
    if view["role"] == "discovery_index" or not exact_capture(cap):
        return view
    raw = read(cap)
    if raw is None:
        return view
    if len(raw) != cap["bytes"] or sha256(raw).hexdigest() != cap["sha256"]:
        raise ValueError("stop challenger source bytes differ from the native receipt")
    text, truncated = source_view(cap, raw)
    view.update(excerpt=text[:1200], excerpt_truncated=truncated or len(text) > 1200)
    return view


def observations(state, config, result, reference):
    child = config["challenge_stop"]["child"]
    attempt = reference["attempt"]
    with closing(source_db(state)) as db:
        actor, answer, inputs = _terminal(db, child, attempt)
        mark = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event='investigation_reads'",
                          (child, attempt)).fetchall()
    receipt = json.loads((state/"receipts"/(digest(attempt)+".json")).read_bytes())
    packet = dict(mission=child, attempt=attempt, binding=actor["binding"], payload=inputs)
    validate_receipt(config["nodes"][actor["node"]], packet, receipt)
    reason = answer.get("stop_reason")
    if (not isinstance(reason, str) or result["mission"] != child or reason != result.get("archive_reason")
            or actor["agent"] != actor["node"] or actor["agent"] != config["challenge_stop"]["challenger"]
            or actor["native_id"] != receipt["native_id"] or actor["native_id"] != reference["native_turn"]
            or digest(reason) != reference["text_sha256"] or receipt["status"] != "completed"
            or goal_result(dict(receipt, wire_format="json-or-single-fence"), "hermes") != answer
            or len(mark) != 1 or len(receipt["captures"]) > inputs["worker_limits"]["max_reads"]):
        raise ValueError("stop challenger handoff differs from its native opinion or bounded reads")
    journal = json.loads(mark[0][0])
    pin = submission_receipt_digest(receipt)
    if journal["receipt_sha256"] != pin:
        raise ValueError("stop challenger reads differ from their original receipt")
    captured = {(c["url"], c["sha256"], c["length"]) for c in journal["captures"]}
    def read(cap):
        if (cap["url"], cap["sha256"], cap["bytes"]) in captured:
            return (state/"investigation-sources"/cap["sha256"]).read_bytes()
        return None
    indexes = {s["url"] for s in config["public_request_channels"]}
    eligible = scoped_captures(config, inputs, receipt["captures"], read)
    omitted = len(receipt["captures"]) - len(eligible)
    opinion = {} if omitted else dict(opinion=reason[:1600], opinion_truncated=len(reason)>1600)
    return dict(mission=child, attempt=attempt, native_turn=actor["native_id"], author=actor["agent"],
                receipt_sha256=pin, **opinion, opinion_sha256=digest(reason), out_of_scope_reads=omitted,
                captures=[capture_view(cap,indexes,read) for cap in eligible],
                scope="The stop is this challenger's attributed opinion. Captures are this peer's historical reads "
                      "in source order. Only a retained and verified capture has an excerpt. These reads do not "
                      "establish unmet demand or authorize development or a whole-group stop.")
