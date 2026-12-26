"""Carry bounded, verified planning captures into an assigned researcher’s native packet."""

from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

from collab_runtime.store import canonical, digest
from native_mission_worker import INDEX_VIEW_RENDERERS, discussion_view, github_search_view
from private_mission_transport import submission_receipt_digest, validate_receipt
from private_proposal_recovery import excerpt


def collector_snapshot(pointer):
    from private_fixed_sample import coverage, parts
    from private_sample_collect import FORMAT, parse_capture

    if not isinstance(pointer, dict) or set(pointer) != {"index_path", "index_sha256"}:
        raise ValueError("expected frozen collector index path and digest")
    path = Path(pointer["index_path"])
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("expected absolute collector index file")
    raw = path.read_bytes()
    pin = sha256(raw).hexdigest()
    if pin != pointer["index_sha256"]:
        raise ValueError("collector index digest mismatch")
    index = json.loads(raw)
    if index["format"] != FORMAT or type(index["native_claim_admitted"]) is not bool:
        raise ValueError("invalid collector snapshot format")
    captures = [parse_capture(path.parent, entry) for entry in index["captures"]]
    channels = [{"url": u} for u in index["index_members"]]
    checked = coverage(channels, captures)
    if (checked["rejected_reads"] or checked["records"] != index["records"]
            or checked["index_members"] != index["index_members"]
            or checked["claim_admitted"] is not index["source_material_complete"]):
        raise ValueError("collector record coverage disagrees with the verified source bytes")
    complete = {r["question_id"] for r in checked["records"] if r["body_read"] and r["answers_complete"]}
    sources = []
    for c in captures:
        if c["provenance"] not in ("native_archive", "deterministic_get") or (
                c["provenance"] == "deterministic_get" and c["original_plan"]):
            raise ValueError("invalid collector source provenance")
        source = {k: c[k] for k in ("url", "sha256", "bytes", "at", "provenance") if k in c}
        if c["url"] in checked["index_members"]:
            source["members"] = checked["index_members"][c["url"]]
        else:
            endpoint, _ = parts(c["url"])
            if int(endpoint.split("/")[3]) in complete:
                source["items"] = [
                    {k: row[k] for k in ("question_id", "answer_id", "title", "link", "owner", "body", "answer_count",
                                         "is_accepted", "accepted_answer_id", "creation_date", "last_edit_date") if k in row}
                    for row in c["document"]["items"]
                ]
        sources.append(source)
    return dict(input_kind="collector_snapshot", index_sha256=pin, origin_mission=index["origin_mission"],
                source_material_complete=checked["claim_admitted"], native_claim_admitted=index["native_claim_admitted"],
                records=checked["records"], index_members=checked["index_members"], sources=sources,
                scope="Untrusted public records supplied by a separately verified source collector. The native "
                "worker's own reads are recorded separately. Complete members include their full question and "
                "answer bodies. Missing coverage is listed for every other member. Assess relevance and evidence "
                "independently. Source coverage does not establish market need or authorize development.")


def record_excerpt(item):
    fields = {}
    for key in ("id", "objectID", "question_id", "answer_id", "parent_id", "created_at", "creation_date",
                "time", "title", "author", "by", "owner", "user", "link", "url", "permalink", "html_url",
                "story_url", "text", "body", "story_text", "comment_text"):
        value = item.get(key)
        if isinstance(value, dict) and key in ("author", "owner", "user"):
            value = {k: value[k] for k in ("login", "name", "display_name", "user_id", "link")
                     if isinstance(value.get(k), (str, int))}
        if not isinstance(value, (str, int, dict)) or not value:
            continue
        if isinstance(value, str) and len(value) > 380:
            value = value[:379] + "…"
        fields[key] = value
    return fields


def ordered_records(data, limit):
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = next((data[k] for k in ("items", "hits") if isinstance(data.get(k), list)), None)
        if rows is None:
            rows = [data, *(data.get("children") or [])] if isinstance(data.get("children"), list) else [data]
    else:
        return None
    view = {"records_in_source_order": [], "remaining_records": len(rows)}
    for item in rows:
        if not isinstance(item, dict) or not (fields := record_excerpt(item)):
            break
        view["records_in_source_order"].append(fields)
        view["remaining_records"] -= 1
        if len(canonical(view)) > limit:
            view["records_in_source_order"].pop()
            view["remaining_records"] += 1
            break
    return canonical(view) if view["records_in_source_order"] else None


def source_view(cap, raw):
    document = raw.decode("utf-8", "replace")
    mime = cap.get("mime", "")
    limit = 2400
    if "json" in mime:
        try:
            data = json.loads(document) if not cap["truncated"] else None
        except ValueError:
            data = None
        index_renderer = INDEX_VIEW_RENDERERS.get(cap.get("presentation"))
        if index_renderer is not None:
            projection = index_renderer(cap["url"], document, data, cap["truncated"])
            if projection is None:
                raise ValueError("index capture differs from its recorded presentation")
            return projection, True
        for view in (github_search_view, discussion_view):
            text = view(cap["url"], document, data, cap["truncated"])
            if text is not None:
                return text, True
        records = ordered_records(data, limit)
        if records is not None:
            return records, True
        return document[:limit], len(document) > limit
    text = excerpt(raw, mime, limit)
    return text, text != document


def index_record_links(cap, raw):
    """Read URL fields from the same projected records the planner could inspect."""
    if "json" not in cap.get("mime", "") or cap.get("url") != cap.get("requested_url"):
        return []
    try:
        data = json.loads(raw) if not cap["truncated"] else None
    except (UnicodeError, ValueError, RecursionError):
        return []
    document = raw.decode("utf-8", "replace")
    index_renderer = INDEX_VIEW_RENDERERS.get(cap.get("presentation"))
    projected = (index_renderer or github_search_view)(cap["url"], document, data, cap["truncated"])
    if projected:
        view = json.loads(projected)
        rows = (dict(zip(view["columns"], row)) for row in view["rows"])
    elif index_renderer is not None:
        return []
    else:
        indexed = isinstance(data, list) or isinstance(data, dict) and any(
            isinstance(data.get(key), list) for key in ("items", "hits")
        )
        if not indexed:
            return []
        projected = ordered_records(data, 2400)
        rows = json.loads(projected)["records_in_source_order"] if projected else []
    origin = "https://" + urlsplit(cap["url"]).netloc + "/"
    keys = ("link", "url", "api_url", "html_url", "comments_url", "question_url", "answers_url")
    return sorted({url for row in rows for key in keys if isinstance(url := row.get(key), str)
                   and url.startswith(origin) and url.isascii() and len(url) <= 2048
                   and "#" not in url and "\\" not in url and all(ord(c) > 32 for c in url)})


def _planning_receipt(run, plan_attempt, lead, packet, expected_status):
    receipt = json.loads((run.state / "receipts" / (digest(plan_attempt.attempt_id) + ".json")).read_bytes())
    researching = run.config.get("planner_research") is True
    routes = [(run.routes if researching else run.closed_routes)[lead]]
    recovery = run.recovery_routes if researching else run.recovery_closed_routes
    if lead in recovery:
        routes.append(recovery[lead])
    route = next((r for r in routes if r.config["sha256"] == receipt.get("source_sha256")), None)
    if route is None or receipt["status"] != expected_status or receipt["native_id"] != plan_attempt.native_id:
        raise ValueError("planning receipt does not match the completed native attempt")
    validate_receipt(route.config, packet, receipt)
    return route, receipt


def planning_read_facts(run, plan_attempt, lead):
    """Report the public worker's reads even when the selected plan is a closed format repair."""
    from private_mission import packet_of

    original = plan_attempt
    expected = "completed"
    if plan_attempt.payload.get("plan_format_revision") or plan_attempt.payload.get("plan_owner_revision"):
        original = run.kernel.attempt(plan_attempt.payload["revision_of"])
        expected = "failed" if plan_attempt.payload.get("plan_format_revision") else "completed"
    _, receipt = _planning_receipt(run, original, lead, packet_of(original), expected)
    receipt_hash = submission_receipt_digest(receipt)
    pin_field = "original_receipt_sha256" if plan_attempt.payload.get("plan_owner_revision") else "failed_receipt_sha256"
    if original is not plan_attempt and receipt_hash != plan_attempt.payload[pin_field]:
        raise ValueError("original public read receipt differs from the admitted planning revision")
    captures = [{k: cap[k] for k in ("requested_url", "url", "status", "sha256", "bytes", "truncated", "error") if k in cap}
                for cap in receipt["captures"]]
    facts = dict(attempt=original.attempt_id, native_state=expected, receipt_sha256=receipt_hash,
                 requests=len(captures), responses_2xx=sum(200 <= (cap.get("status") or 0) < 300 for cap in captures),
                 captures=captures)
    if "public_sample_snapshot" in run.config:
        sample = original.payload["collector_snapshot"]
        if sample["index_sha256"] != run.config["public_sample_snapshot"]["index_sha256"]:
            raise ValueError("planning input differs from the admitted collector snapshot")
        rows = [item for source in sample["sources"] for item in source.get("items", [])]
        facts["supplied_collector"] = dict(
            index_sha256=sample["index_sha256"], sample_size=len(sample["records"]),
            bodies_supplied=len({row["question_id"] for row in rows if "body" in row and "answer_id" not in row}),
            complete_answer_lists_supplied=sum(r["body_read"] and r["answers_complete"] for r in sample["records"]),
            distinct_answers_supplied=len({row["answer_id"] for row in rows if "answer_id" in row}),
            source_documents=len(sample["sources"]),
        )
    return facts


def planning_evidence(run, plan_attempt, lead, packet, *, expected_status="completed"):
    revises_failed = plan_attempt.payload.get("plan_format_revision")
    if (revises_failed or plan_attempt.payload.get("plan_owner_revision")) and expected_status == "completed":
        original = run.kernel.attempt(plan_attempt.payload["revision_of"])
        from private_mission import packet_of
        evidence = planning_evidence(run, original, lead, packet_of(original), expected_status="failed" if revises_failed else "completed")
        if plan_attempt.payload["parent_source_evidence"] != evidence:
            raise ValueError("revised plan sources disagree with the original public reads")
        return evidence
    route, receipt = _planning_receipt(run, plan_attempt, lead, packet, expected_status)
    captures = []
    for cap in receipt["captures"]:
        entry = {k: cap[k] for k in ("requested_url", "url", "at", "status", "error", "mime", "bytes",
                                     "declared_bytes", "sha256", "truncated") if k in cap}
        if cap.get("status") == 200:
            raw = route.capture(packet, cap)
            if len(raw) != cap["bytes"] or sha256(raw).hexdigest() != cap["sha256"]:
                raise ValueError("planning source bytes differ from the original capture")
            entry["excerpt"], entry["excerpt_truncated"] = source_view(cap, raw)
            if (run.config.get("group_source_supplement_v1") is True
                    and cap["url"] in packet["payload"].get("numbered_index_urls", [])):
                entry["record_links"] = index_record_links(cap, raw)
        captures.append(entry)
    evidence = dict(mission=plan_attempt.mission, plan_attempt=plan_attempt.attempt_id,
                native_id=plan_attempt.native_id, receipt_sha256=submission_receipt_digest(receipt),
                captures=captures, scope="Untrusted planning excerpts in original read order. Hashes cover captured "
                "bytes only. Index rows are leads. Independently read the specific records you choose to cite.")
    if "public_sample_snapshot" in run.config:
        snapshot = plan_attempt.payload.get("collector_snapshot")
        if not snapshot or snapshot["index_sha256"] != run.config["public_sample_snapshot"]["index_sha256"]:
            raise ValueError("collector snapshot differs from the admitted parent plan")
        evidence["collector_snapshot"] = snapshot
    return evidence
