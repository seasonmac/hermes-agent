"""Admit a full-sample *reading coverage* claim from archived Stack Exchange receipts, offline."""
import argparse
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qsl, urlsplit

from private_mission_observation import digest, file_digest, report

BASE = "https://api.stackexchange.com/2.3"
ORIGIN = "api.stackexchange.com"
INDEX_PATHS = ("/2.3/questions/no-answers", "/2.3/search/advanced")


def parts(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != ORIGIN or parsed.fragment
            or not parsed.path.startswith("/2.3/")):
        raise ValueError("unexpected source origin or path")
    pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate query parameters")
    return parsed.path, dict(pairs)


def frozen_indexes(channels):
    indexes = {}
    for channel in channels:
        url = channel["url"]
        path, query = parts(url)
        if path not in INDEX_PATHS or path in indexes:
            raise ValueError("expected one zero-answer index and one accepted-answer index")
        expected = {"site": "softwarerecs", "page": "1", "sort": "creation", "order": "desc"}
        if path == INDEX_PATHS[1]:
            expected["accepted"] = "true"
        if (set(query) != set(expected) | {"fromdate", "todate", "pagesize"}
                or any(query[k] != v for k, v in expected.items())
                or not all(re.fullmatch(r"[1-9][0-9]{0,10}", query[k]) for k in ("fromdate", "todate", "pagesize"))
                or int(query["fromdate"]) > int(query["todate"]) or int(query["pagesize"]) > 100):
            raise ValueError("invalid fixed index parameters")
        indexes[path] = (url, query)
    if set(indexes) != set(INDEX_PATHS):
        raise ValueError("both frozen index pages are required")
    for name in ("fromdate", "todate", "pagesize"):
        if len({q[name] for _, q in indexes.values()}) != 1:
            raise ValueError("fixed sample cohorts use different bounds")
    return indexes


def items(capture):
    obj = capture["document"]
    if not isinstance(obj, dict) or not isinstance(obj.get("items"), list) or type(obj.get("has_more")) is not bool:
        raise ValueError("invalid or incomplete Stack Exchange page")
    return obj["items"]


def index_ids(capture, path, query):
    rows = items(capture)
    if not rows or len(rows) > int(query["pagesize"]) or (
            capture["document"]["has_more"] and len(rows) != int(query["pagesize"])):
        raise ValueError("empty or incomplete frozen index page")
    ids = []
    dates = []
    for row in rows:
        qid = row.get("question_id")
        created = row.get("creation_date")
        count = row.get("answer_count")
        if (type(qid) is not int or qid < 1 or type(created) is not int or
                not int(query["fromdate"]) <= created <= int(query["todate"]) or type(count) is not int or
                (path == INDEX_PATHS[0] and (count != 0 or row.get("accepted_answer_id") is not None)) or
                (path == INDEX_PATHS[1] and (count < 1 or type(row.get("accepted_answer_id")) is not int))):
            raise ValueError("index row violates frozen cohort")
        ids.append(qid)
        dates.append(created)
    if dates != sorted(dates, reverse=True) or len(set(ids)) != len(ids):
        raise ValueError("index order or membership is inconsistent")
    return ids


def eligible_url(qid, answers=False):
    return f"{BASE}/questions/{qid}" + ("/answers" if answers else "") + (
        "?site=softwarerecs&filter=withbody" + ("&pagesize=3" if answers else ""))


def public_reference(url, indexes):
    try:
        path, query = parts(url)
    except (ValueError, TypeError, AttributeError):
        return "[redacted-url]"
    allowed = {"withbody", "softwarerecs", "true", "creation", "desc"}
    if ((path not in indexes and not re.fullmatch(r"/2\.3/questions/[1-9][0-9]*(/answers)?", path))
            or not set(query) <= {"fromdate","todate","pagesize","page","site","accepted","sort","order","filter"}
            or any(value not in allowed and not re.fullmatch(r"[0-9]{1,11}", value) for value in query.values())):
        return "[redacted-url]"
    return url


def coverage(channels, captures):
    indexes = frozen_indexes(channels)
    cohorts = {}
    for c in captures:
        if not c["original_plan"] or not c["ok"] or c["requested_url"] != c["url"]:
            continue
        for path, (url, query) in indexes.items():
            if c["url"] == url:
                ids = index_ids(c, path, query)
                if path in cohorts and cohorts[path] != ids:
                    raise ValueError("original plan captured different members for one index")
                cohorts[path] = ids
    if set(cohorts) != set(indexes):
        raise ValueError("missing complete exact original index captures")
    members = set(cohorts[INDEX_PATHS[0]] + cohorts[INDEX_PATHS[1]])
    if len(members) != sum(len(ids) for ids in cohorts.values()):
        raise ValueError("contradictory cohort membership")
    bodies, answers = {}, defaultdict(dict)
    issues = []
    for c in captures:
        try:
            if not c["ok"] or c["url"] != c["requested_url"]:
                raise ValueError("failed, redirected or incomplete read")
            path, query = parts(c["url"])
            if path in indexes:
                if query != indexes[path][1]:
                    changed = sorted(k for k in query.keys() | indexes[path][1].keys() if query.get(k) != indexes[path][1].get(k))
                    raise ValueError("changed or missing index parameters: " + ", ".join(changed))
                if index_ids(c, path, query) != cohorts[path]:
                    raise ValueError("later index membership differs from original")
                continue
            match = re.fullmatch(r"/2\.3/questions/([1-9][0-9]*)(/answers)?", path)
            if not match or (qid := int(match[1])) not in members:
                raise ValueError("record outside frozen sample")
            is_answers = bool(match[2])
            page = query.pop("page", "1") if is_answers else "1"
            if not re.fullmatch(r"[1-9][0-9]{0,5}", page) or query != parts(eligible_url(qid, is_answers))[1]:
                raise ValueError("record source parameters differ from frozen protocol")
            rows = items(c)
            if any(row.get("question_id") != qid or not isinstance(row.get("body"), str)
                   or not row["body"].strip() for row in rows):
                raise ValueError("source body does not belong to requested record")
            if is_answers:
                ids = [row.get("answer_id") for row in rows]
                more = c["document"]["has_more"]
                if (len(ids) > 3 or (more and len(ids) != 3) or any(type(i) is not int or i < 1 for i in ids)
                        or len(set(ids)) != len(ids)):
                    raise ValueError("invalid answer page")
                observation = (ids, more)
                existing = answers[qid].setdefault(int(page), observation)
                if existing != observation:
                    raise ValueError("conflicting duplicate answer pages")
            else:
                if (len(rows) != 1 or c["document"]["has_more"] or type(rows[0].get("answer_count")) is not int
                        or rows[0]["answer_count"] < 0):
                    raise ValueError("missing question body or answer count")
                if bodies.setdefault(qid, rows[0]["answer_count"]) != rows[0]["answer_count"]:
                    raise ValueError("question answer counts changed between captures")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            issues.append({"node": c["node"], "requested_url": public_reference(c["requested_url"], indexes), "sha256": c.get("sha256"),
                           "reason": str(exc)})
    records = []
    for qid in sorted(members):
        pages = answers.get(qid, {})
        page_ids = [i for page in sorted(pages) for i in pages[page][0]]
        complete = bool(pages) and (sorted(pages) == list(range(1, len(pages) + 1))
            and all(more == (page < len(pages)) for page, (_, more) in pages.items())
            and len(set(page_ids)) == len(page_ids) == bodies.get(qid))
        records.append(dict(question_id=qid, question_url=eligible_url(qid), answers_url=eligible_url(qid, True),
                            body_read=qid in bodies, answers_complete=complete, answer_pages_read=sorted(pages)))
    return dict(claim="complete question bodies and answer pages for the frozen sample",
                claim_admitted=not issues and all(r["body_read"] and r["answers_complete"] for r in records),
                index_members={indexes[path][0]: ids for path, ids in cohorts.items()},
                records=records, rejected_reads=issues)


def db_at(state):
    return sqlite3.connect((state / "mission.sqlite").resolve().as_uri() + "?mode=ro", uri=True)


def archived_reads(state, *, parent):
    exported = report(state)
    if exported["runner_active"] or not exported["runner_observation_present"]:
        raise ValueError("concluded private ledger required")
    output = []
    for attempt in exported["attempts"]:
        native = attempt["native"]
        if not native or attempt["state"] not in ("completed", "failed"):
            raise ValueError("incomplete attempt receipt")
        receipt_path = state / "receipts" / (digest(attempt["attempt_id"]) + ".json")
        if file_digest(receipt_path) != native["receipt_sha256"]:
            raise ValueError("changed native receipt")
        receipt = json.loads(receipt_path.read_bytes())
        for cap in receipt["captures"]:
            ok = (cap.get("status") == 200 and cap.get("truncated") is False and not cap.get("error")
                  and cap.get("mime") == "application/json")
            data = None
            if ok:
                pin = cap.get("sha256", "")
                if not re.fullmatch(r"[0-9a-f]{64}", pin):
                    raise ValueError("invalid capture digest")
                blob = state / "market-sources" / pin
                if blob.is_symlink() or blob.parent.is_symlink():
                    raise ValueError("symlinked source archive")
                raw = blob.read_bytes()
                if sha256(raw).hexdigest() != pin or len(raw) != cap["bytes"]:
                    raise ValueError("archived native capture bytes missing or changed")
                data = json.loads(raw)
            output.append(dict(**cap, node=attempt["node"], original_plan=parent and attempt["role"] == "plan",
                               native_turn=native["native_id"], attempt=attempt["attempt_id"], ledger=str(state),
                               receipt_sha256=native["receipt_sha256"], ok=ok, document=data))
    return output


def evidence_inputs(parent_state):
    parent = parent_state.resolve()
    cfg = json.loads((parent / "contract.json").read_bytes())
    with closing(db_at(parent)) as db:
        row = db.execute("SELECT payload FROM attempts WHERE mission=? AND step='plan'", (cfg["mission"],)).fetchone()
        channels = json.loads(row[0])["public_request_channels"] if row else None
        if channels != cfg["public_request_channels"]:
            raise ValueError("frozen planning channels differ from the parent contract")
        linked = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_stop_challenges'").fetchone():
            linked = db.execute("SELECT contract,result FROM private_stop_challenges WHERE parent=?", (cfg["mission"],)).fetchone()
    reads = archived_reads(parent, parent=True)
    if linked:
        authority, returned = json.loads(linked[0]), json.loads(linked[1]) if linked[1] else None
        peer = Path(authority["state"])
        peer_cfg = json.loads((peer / "contract.json").read_bytes())
        observed = json.loads((peer / "observation.json").read_bytes())
        if (authority["parent"] != cfg["mission"] or peer_cfg["challenge_stop"] != authority or not returned
                or returned != observed["stop_challenge"] or returned["result_sha256"] != digest(observed["projects"][0])):
            raise ValueError("unbound or incomplete peer observation")
        reads.extend(archived_reads(peer, parent=False))
    return cfg, channels, reads


def audit(parent_state):
    cfg, channels, reads = evidence_inputs(parent_state)
    return {"mission": cfg["mission"], **coverage(channels, reads)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True, help="archived parent Mission with both exact index pages")
    args = parser.parse_args()
    result = audit(args.state)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["claim_admitted"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
