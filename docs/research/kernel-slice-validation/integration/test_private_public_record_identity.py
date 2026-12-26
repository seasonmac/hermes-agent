import json
from hashlib import sha256
import sqlite3

from private_public_record_identity import record_digest, verified_record_digests


def test_same_record_retains_identity_across_quota_changes_only():
    url = "https://api.stackexchange.com/2.3/questions/79699?site=softwarerecs&filter=withbody"
    body = dict(items=[dict(question_id=79699, body="offline request")], has_more=False, quota_max=300, quota_remaining=286)
    def raw(**changes):
        return json.dumps(dict(body, **changes)).encode()

    original = record_digest(url, raw())
    assert original and record_digest(url, raw(quota_remaining=284)) == original
    assert record_digest(url, raw(items=[dict(question_id=79699, body="updated request")])) != original
    assert record_digest(url, raw(has_more=True)) != original
    assert not record_digest(url, raw(items=[]))
    assert not record_digest(url, raw(items=[dict(question_id=79698)]))
    assert not record_digest(url.replace("api.stackexchange.com", "example.org"), raw())

    # Only raw bytes actually registered by the review gate may prove identity.
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE native_review_sources(sha256 TEXT, bytes BLOB)")
    digest = sha256(raw()).hexdigest()
    source = dict(url=url, sha256=digest, length=len(raw()))
    assert verified_record_digests(db, [source]) == {}
    db.execute("INSERT INTO native_review_sources VALUES(?,?)", (digest, raw()))
    assert verified_record_digests(db, [source]) == {url: original}
    db.execute("UPDATE native_review_sources SET bytes=?", (raw(quota_remaining=284),))
    assert verified_record_digests(db, [source]) == {}
