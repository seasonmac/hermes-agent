"""Compare the public contents of verified Stack Exchange question responses across visits."""
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from collab_runtime.store import digest


def record_digest(url, raw):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "api.stackexchange.com":
        return None
    match = re.fullmatch(r"/2\.3/questions/(\d+)", parsed.path)
    if not match:
        return None
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        return None
    items = value["items"]
    if len(items) != 1 or not isinstance(items[0], dict) or items[0].get("question_id") != int(match[1]):
        return None
    return digest({key: body for key, body in value.items() if key not in {"quota_remaining", "quota_max"}})


def verified_record_digests(db, sources):
    records = {}
    for source in sources:
        row = db.execute("SELECT bytes FROM native_review_sources WHERE sha256=?", (source["sha256"],)).fetchone()
        if not row or len(row[0]) != source["length"] or sha256(row[0]).hexdigest() != source["sha256"]:
            continue
        fingerprint = record_digest(source["url"], row[0])
        if fingerprint:
            records[source["url"]] = fingerprint
    return records
