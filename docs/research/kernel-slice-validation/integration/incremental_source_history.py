"""Replay pinned daily public captures into an isolated, append-only source history.

Run with the collaboration runtime's src directory on PYTHONPATH:
    python incremental_source_history.py LOCAL_HISTORY.sqlite WINDOW.json

Each manifest contains observed_utc in YYYY-MM-DDTHH:MM:SSZ format and a
captures list. Give each capture a unique channel, public API url, relative
path, and sha256 of decoded response bytes. Paths ending in .gz are
decompressed. For an unavailable channel, supply unavailable with a reason
in place of the path and digest. Ingest unseen windows in UTC order.

An optional closed_opportunities map is keyed by canonical record identity.
Each entry provides the prior decision_sha256 and an already observed
baseline_utc and baseline_text_sha256. These external decision references
and new textual fingerprints are leads for renewed review.
"""

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from private_fixed_sample import parts
from private_primary_evidence_identity import API, WEB
from private_stack_question_identity import SITE, web_key


SHA256 = re.compile(r"[0-9a-f]{64}")
GITHUB_REPO = re.compile(r"/repos/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/issues")
STACK_DIRECT = re.compile(r"/2\.3/questions/([1-9][0-9]*)")
STACK_INDEX = {"/2.3/questions", "/2.3/questions/no-answers", "/2.3/search", "/2.3/search/advanced"}
SCHEMA = """
    CREATE TABLE IF NOT EXISTS discovery_windows (
      observed_utc TEXT PRIMARY KEY, manifest BLOB NOT NULL, report TEXT NOT NULL
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS discovery_captures (
      sha256 TEXT PRIMARY KEY, raw BLOB NOT NULL
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS discovery_records (
      identity TEXT PRIMARY KEY, first_seen_utc TEXT NOT NULL
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS discovery_text (
      identity TEXT, sha256 TEXT, first_seen_utc TEXT NOT NULL,
      PRIMARY KEY (identity, sha256)
    ) WITHOUT ROWID;
"""


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON fields")
    return result


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique_object)


def _check_utc(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError("expected a UTC timestamp with seconds")
    datetime.fromisoformat(value)


def _github_identity(row, endpoint, repo):
    api = API.fullmatch(row.get("url", "")) if isinstance(row.get("url"), str) else None
    web = WEB.fullmatch(row.get("html_url", "")) if isinstance(row.get("html_url"), str) else None
    if (api is None or web is None or api[2] in {".", ".."}
            or type(row.get("number")) is not int
            or api[3] != str(row["number"])
            or tuple(part.lower() for part in api.groups()) != tuple(part.lower() for part in web.groups())
            or (repo and urlsplit(api[0]).path.rsplit("/", 1)[0].lower() != repo.lower())
            or (endpoint and endpoint[0].lower() != api[0].lower())):
        raise ValueError("GitHub record identity disagrees with the frozen endpoint or alias")
    return f"gh:{api[1].lower()}/{api[2].lower()}:{api[3]}"


def _github_rows(parsed, document):
    endpoint = API.fullmatch("https://api.github.com" + parsed.path)
    if endpoint:
        rows, complete = [document], True
    elif GITHUB_REPO.fullmatch(parsed.path):
        rows, complete = document, True
    elif parsed.path == "/search/issues" and isinstance(document, dict):
        rows, complete = document.get("items"), document.get("incomplete_results") is False
    else:
        raise ValueError("unsupported GitHub issue endpoint")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("invalid GitHub issue records")
    repo = parsed.path if GITHUB_REPO.fullmatch(parsed.path) else None
    return complete, [(_github_identity(row, endpoint, repo), row) for row in rows if "pull_request" not in row]


def _stack_rows(url, document):
    path, query = parts(url)
    site = query.get("site", "")
    direct = STACK_DIRECT.fullmatch(path)
    if (not re.fullmatch(SITE, site) or (not direct and path not in STACK_INDEX)
            or not isinstance(document, dict) or type(document.get("has_more")) is not bool
            or not isinstance(rows := document.get("items"), list)):
        raise ValueError("unsupported or invalid Stack Exchange question response")
    if direct and (len(rows) != 1 or document["has_more"]):
        raise ValueError("Stack Exchange direct question response is incomplete")
    result = []
    for row in rows:
        if not isinstance(row, dict) or type(row.get("question_id")) is not int or "answer_id" in row:
            raise ValueError("invalid Stack Exchange question record")
        number = str(row["question_id"])
        if web_key(row.get("link")) != (site, number) or (direct and direct[1] != number):
            raise ValueError("Stack Exchange record identity disagrees with the frozen endpoint or alias")
        result.append((f"se:{site}:{number}", row))
    return not document["has_more"], result


def _captures(root, entries):
    coverage, archives = {}, {}
    observed = defaultdict(lambda: {"captures": {}, "text_sha256": set()})
    for entry in entries:
        channel, url = entry["channel"], entry["url"]
        parsed = urlsplit(url)
        if (not isinstance(channel, str) or not channel or channel in coverage
                or parsed.scheme != "https" or parsed.fragment or not parsed.netloc
                or parsed.username or parsed.password):
            raise ValueError("expected unique channels with HTTPS source URLs")
        if "unavailable" in entry:
            if set(entry) != {"channel", "url", "unavailable"} or not isinstance(entry["unavailable"], str) or not entry["unavailable"].strip():
                raise ValueError("unavailable capture requires exactly one coverage reason")
            coverage[channel] = {"status": "unavailable", "reason": entry["unavailable"]}
            continue
        pin = entry["sha256"]
        file = Path(entry["path"])
        if (set(entry) != {"channel", "url", "path", "sha256"}
                or not SHA256.fullmatch(pin) or file.is_absolute()
                or not (archive := (root / file).resolve()).is_relative_to(root)):
            raise ValueError("expected pinned capture under the manifest directory")
        raw = gzip.decompress(archive.read_bytes()) if file.suffix == ".gz" else archive.read_bytes()
        if sha256(raw).hexdigest() != pin:
            raise ValueError(f"capture digest mismatch for {channel}")
        document = _json(raw)
        if parsed.netloc == "api.github.com":
            complete, rows = _github_rows(parsed, document)
        elif parsed.netloc == "api.stackexchange.com":
            complete, rows = _stack_rows(url, document)
        else:
            raise ValueError("unsupported public capture origin")
        coverage[channel] = {"status": "captured" if complete else "partial", "sha256": pin}
        archives[pin] = raw
        for identity, row in rows:
            record = observed[identity]
            record["captures"][channel] = pin
            title, body = row.get("title"), row.get("body")
            if isinstance(title, str) and isinstance(body, str) and body.strip():
                text = json.dumps([title, body.replace("\r\n", "\n")], ensure_ascii=False).encode()
                record["text_sha256"].add(sha256(text).hexdigest())
    return coverage, archives, observed


def _closed_record(db, identity, entry, when):
    if set(entry) != {"decision_sha256", "baseline_utc", "baseline_text_sha256"}:
        raise ValueError("closed opportunity requires a decision and observed baseline")
    decision, baseline, pin = (entry[k] for k in ("decision_sha256", "baseline_utc", "baseline_text_sha256"))
    _check_utc(baseline)
    if not (SHA256.fullmatch(decision) and SHA256.fullmatch(pin) and baseline < when):
        raise ValueError("invalid closed opportunity baseline")
    row = db.execute("SELECT report FROM discovery_windows WHERE observed_utc = ?", (baseline,)).fetchone()
    if not row or pin not in _json(row[0])["observations"].get(identity, {}).get("text_sha256", []):
        raise ValueError("closed opportunity baseline was not observed")


def _delta(db, when, observed, closed):
    new, newly_read, changed, reopen = [], {}, {}, {}
    for identity, entry in closed.items():
        _closed_record(db, identity, entry, when)
    for identity, record in sorted(observed.items()):
        row = db.execute("SELECT first_seen_utc FROM discovery_records WHERE identity = ?", (identity,)).fetchone()
        prior = {pin for pin, in db.execute("SELECT sha256 FROM discovery_text WHERE identity = ?", (identity,))}
        versions = sorted(record["text_sha256"])
        novel = sorted(set(versions) - prior)
        record.update(first_seen_utc=row[0] if row else when, text_sha256=versions)
        if row is None:
            new.append(identity)
            db.execute("INSERT INTO discovery_records VALUES (?, ?)", (identity, when))
        elif novel:
            if prior:
                changed[identity] = novel
                if identity in closed:
                    reopen[identity] = {**closed[identity], "new_text_sha256": novel}
            else:
                newly_read[identity] = novel
        db.executemany("INSERT INTO discovery_text VALUES (?, ?, ?)", [(identity, pin, when) for pin in novel])
    return {"new_records": new, "newly_read_records": newly_read,
            "changed_records": changed, "reopen_candidates": reopen}


def ingest(database, manifest):
    """Seal an archived UTC window and return its durable, repeatable delta."""
    path = Path(manifest).resolve()
    raw = path.read_bytes()
    window = _json(raw)
    when = window["observed_utc"]
    _check_utc(when)
    entries = window["captures"]
    closed = window.get("closed_opportunities", {})
    if not isinstance(entries, list) or not entries or not isinstance(closed, dict):
        raise ValueError("expected a nonempty list of captures and a closure map")
    coverage, archives, observed = _captures(path.parent, entries)
    with closing(sqlite3.connect(database)) as db:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT manifest, report FROM discovery_windows WHERE observed_utc = ?", (when,)).fetchone()
            if prior:
                if prior[0] != raw:
                    raise ValueError("window already sealed with a different manifest")
                return _json(prior[1])
            latest = db.execute("SELECT MAX(observed_utc) FROM discovery_windows").fetchone()[0]
            if latest and when <= latest:
                raise ValueError("unseen windows must be ingested in UTC order")
            report = {
                "observed_utc": when,
                "manifest_sha256": sha256(raw).hexdigest(),
                "coverage": coverage,
                "observations": dict(observed),
                **_delta(db, when, observed, closed),
            }
            db.executemany("INSERT OR IGNORE INTO discovery_captures VALUES (?, ?)", archives.items())
            db.execute("INSERT INTO discovery_windows VALUES (?, ?, ?)", (when, raw, json.dumps(report, sort_keys=True)))
            return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="local SQLite history dedicated to these captures")
    parser.add_argument("manifest", type=Path, help="JSON manifest and relative paths to archived responses")
    args = parser.parse_args()
    print(json.dumps(ingest(args.database, args.manifest), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
