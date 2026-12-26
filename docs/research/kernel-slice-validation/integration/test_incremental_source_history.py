"""Exercise incremental source history using pinned synthetic and archived public pages."""

from hashlib import sha256
import json
from pathlib import Path

import pytest


REPO = "https://api.github.com/repos/example/notes/issues"
SEARCH = "https://api.github.com/search/issues?q=repo%3Aexample%2Fnotes"
STACK = "https://api.stackexchange.com/2.3/questions?site=softwarerecs&filter=withbody"
KEY = "gh:example/notes:42"
DAY1 = "2026-11-20T00:00:00Z"
DAY2 = "2026-11-21T00:00:00Z"
DAY3 = "2026-11-22T00:00:00Z"


def issue(title="Offline access", **fields):
    return {
        "number": 42,
        "url": REPO + "/42",
        "html_url": "https://github.com/example/notes/issues/42",
        "title": title,
        "body": "I need to read my notes offline.",
        **fields,
    }


def archive(path, channel, url, body):
    import gzip

    raw = json.dumps(body).encode() if not isinstance(body, bytes) else body
    path.write_bytes(gzip.compress(raw) if path.suffix == ".gz" else raw)
    return {"channel": channel, "url": url, "path": path.name, "sha256": sha256(raw).hexdigest()}


def window(tmp_path, when, captures, closed=None):
    manifest = tmp_path / "window.json"
    manifest.write_text(json.dumps({
        "observed_utc": when,
        "captures": captures,
        "closed_opportunities": closed or {},
    }))
    return manifest


def test_matches_same_issue_across_indexes_and_keeps_missing_coverage(tmp_path):
    from incremental_source_history import ingest

    repo = archive(tmp_path / "repo.json", "repository", REPO, [issue()])
    search = archive(tmp_path / "search.json", "search", SEARCH, {
        "items": [issue(html_url="https://github.com/Example/Notes/issues/42", comments=2)],
        "incomplete_results": False,
    })
    missing = {"channel": "question-list", "url": STACK, "unavailable": "timeout"}
    db = tmp_path / "history.sqlite"
    first = ingest(db, window(tmp_path, DAY1, [repo, search, missing]))

    assert first["new_records"] == [KEY]
    assert first["changed_records"] == {}
    assert first["coverage"]["question-list"] == {"status": "unavailable", "reason": "timeout"}
    assert first["observations"][KEY]["captures"] == {"repository": repo["sha256"], "search": search["sha256"]}
    assert first["observations"][KEY]["first_seen_utc"] == DAY1
    assert len(first["observations"][KEY]["text_sha256"]) == 1

    search = archive(tmp_path / "search.json", "search", SEARCH, {
        "items": [issue(comments=9, updated_at=DAY2)],
        "incomplete_results": False,
    })
    second = ingest(db, window(tmp_path, DAY2, [search]))
    assert second["new_records"] == []
    assert second["changed_records"] == {}
    assert second["observations"][KEY]["first_seen_utc"] == DAY1


def test_distinct_new_text_flags_closed_record_for_reconsideration_once(tmp_path):
    from incremental_source_history import ingest

    db = tmp_path / "history.sqlite"
    prior = archive(tmp_path / "prior.json", "search", SEARCH, {"items": [issue()], "incomplete_results": False})
    before = ingest(db, window(tmp_path, DAY1, [prior]))
    baseline, = before["observations"][KEY]["text_sha256"]
    closed = {KEY: {"decision_sha256": "a" * 64, "baseline_utc": DAY1, "baseline_text_sha256": baseline}}
    changed = archive(tmp_path / "changed.json", "detail", REPO + "/42",
                      issue(body="I need to read and search my notes offline."))
    manifest = window(tmp_path, DAY2, [changed], closed)
    after = ingest(db, manifest)
    version, = after["changed_records"][KEY]
    assert version != baseline
    assert after["reopen_candidates"] == {KEY: {**closed[KEY], "new_text_sha256": [version]}}
    assert ingest(db, manifest) == after
    assert ingest(db, window(tmp_path, DAY3, [prior], closed))["reopen_candidates"] == {}


def test_rejects_mutated_archive_and_same_window_replacement_atomically(tmp_path):
    from incremental_source_history import ingest

    db = tmp_path / "history.sqlite"
    good = archive(tmp_path / "first.json", "search", SEARCH, {"items": [issue()], "incomplete_results": False})
    manifest = window(tmp_path, DAY1, [good])
    (tmp_path / good["path"]).write_bytes(b"{}")
    with pytest.raises(ValueError, match="digest mismatch"):
        ingest(db, manifest)

    fixed = archive(tmp_path / "first.json", "search", SEARCH, {
        "items": [issue()], "incomplete_results": False,
    })
    first = ingest(db, window(tmp_path, DAY1, [fixed]))
    assert first["new_records"] == [KEY]

    replacement = archive(tmp_path / "replacement.json", "search", SEARCH, {
        "items": [issue(body="A different request.")], "incomplete_results": False,
    })
    with pytest.raises(ValueError, match="window already sealed"):
        ingest(db, window(tmp_path, DAY1, [replacement]))
    assert ingest(db, window(tmp_path, DAY1, [fixed])) == first


def test_reads_an_archived_public_github_page_without_selecting_an_issue(tmp_path):
    from incremental_source_history import ingest
    import gzip

    public = Path(__file__).parent / "public-opportunity-source"
    metadata = json.loads((public / "snapshot-v2.json").read_text())["payload"]
    pin = metadata["provenance"]["response_sha256"]
    raw = gzip.decompress((public / f"raw-{pin}.json.gz").read_bytes())
    capture = archive(tmp_path / "public.json.gz", "archive", metadata["query_url"], raw)
    assert capture["sha256"] == pin
    db = tmp_path / "history.sqlite"
    result = ingest(db, window(tmp_path, metadata["captured_at"], [capture]))
    assert "gh:laurent22/joplin:15" in result["new_records"]
    assert len(result["new_records"]) >= 2
    assert result["new_records"] == sorted(result["observations"])


def test_partial_stack_page_preserves_identity_until_full_text_is_first_seen(tmp_path):
    from incremental_source_history import ingest

    db = tmp_path / "history.sqlite"
    key = "se:softwarerecs:62"
    question = {"question_id": 62, "link": "https://softwarerecs.stackexchange.com/questions/62/a-reader",
                "title": "Read a document without internet"}
    page = archive(tmp_path / "page.json", "questions", STACK, {"items": [question], "has_more": True})
    first = ingest(db, window(tmp_path, DAY1, [page]))
    assert first["coverage"]["questions"]["status"] == "partial"
    assert first["new_records"] == [key]
    assert first["observations"][key]["text_sha256"] == []

    detail = archive(tmp_path / "detail.json", "detail",
                     "https://api.stackexchange.com/2.3/questions/62?site=softwarerecs&filter=withbody",
                     {"items": [{**question, "link": "https://softwarerecs.stackexchange.com/q/62",
                                 "body": "<p>I regularly lose connectivity on trains.</p>"}],
                      "has_more": False})
    second = ingest(db, window(tmp_path, DAY2, [detail]))
    assert second["new_records"] == []
    assert second["changed_records"] == {}
    assert second["newly_read_records"] == {key: second["observations"][key]["text_sha256"]}
    assert second["newly_read_records"][key]
    assert second["observations"][key]["first_seen_utc"] == DAY1


def test_rejects_stack_site_alias_mismatch_without_sealing_the_window(tmp_path):
    from incremental_source_history import ingest

    db = tmp_path / "history.sqlite"
    question = {"question_id": 62, "link": "https://stackoverflow.com/questions/62",
                "title": "Ordinary reading request", "body": "Offline document reader"}
    bad = archive(tmp_path / "bad.json", "questions", STACK, {"items": [question], "has_more": False})
    with pytest.raises(ValueError, match="identity disagrees"):
        ingest(db, window(tmp_path, DAY1, [bad]))
    good = archive(tmp_path / "good.json", "questions", STACK, {
        "items": [{**question, "link": "https://softwarerecs.stackexchange.com/questions/62"}],
        "has_more": False,
    })
    assert ingest(db, window(tmp_path, DAY1, [good]))["new_records"] == ["se:softwarerecs:62"]
