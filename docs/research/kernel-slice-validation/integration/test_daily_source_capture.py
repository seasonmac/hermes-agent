"""Exercise a daily intake on exact, sealed public source bytes without external calls."""
import json

import pytest

from native_mission_worker import digest, save
from test_incremental_source_history import DAY1, DAY2, KEY, SEARCH, STACK, issue


def capture(url, folder, payload, **details):
    raw = json.dumps(payload).encode()
    pin = digest(raw)
    path = folder / "captures" / pin
    save(path, raw)
    return dict(url=url, requested_url=url, sha256=pin, path=str(path), bytes=len(raw),
                mime="application/json", status=200, truncated=False, **details)


def test_same_calendar_day_returns_same_result_and_changed_policy_is_rejected(tmp_path):
    from daily_source_capture import collect_day

    calls = []

    def source(url, directory, *, follow_redirects):
        assert not follow_redirects
        calls.append(url)
        if url == STACK:
            raise TimeoutError
        return capture(url, directory, {"items": [issue()], "incomplete_results": False})

    archive, db = tmp_path / "days", tmp_path / "history.sqlite"
    channels = {"github": SEARCH, "stack": STACK}
    first = collect_day(db, archive, channels, DAY1, fetch=source)
    assert first["new_records"] == [KEY]
    assert first["coverage"]["stack"]["status"] == "unavailable"
    replayed = collect_day(db, archive, channels, "2026-11-20T16:00:00Z", fetch=source)
    assert replayed == first and calls == [SEARCH, STACK]
    with pytest.raises(ValueError, match="frozen daily channels"):
        collect_day(db, archive, {"stack": STACK}, DAY1, fetch=source)
    assert calls == [SEARCH, STACK]
    second = collect_day(db, archive, channels, DAY2, fetch=source)
    assert second["new_records"] == [] and second["observations"][KEY]["first_seen_utc"] == DAY1
    assert calls == [SEARCH, STACK, SEARCH, STACK]


def test_interrupted_request_remains_incomplete_on_restart(tmp_path):
    from daily_source_capture import collect_day

    archive, db = tmp_path / "days", tmp_path / "history.sqlite"

    def crash(url, directory, *, follow_redirects):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        collect_day(db, archive, {"github": SEARCH}, DAY1, fetch=crash)

    def forbidden(*args, **kwargs):
        raise AssertionError("restart tried to repeat an uncertain fetch")

    observed = collect_day(db, archive, {"github": SEARCH}, DAY1, fetch=forbidden)
    assert observed["coverage"]["github"] == {"status":"unavailable", "reason":"interrupted_before_capture_committed"}


def test_inexact_sources_cannot_feed_daily_history(tmp_path):
    from daily_source_capture import collect_day

    def wrong(url, directory, *, follow_redirects):
        page = capture(url, directory, {"items": [issue()], "incomplete_results": False})
        return dict(page, url=STACK)

    db, archive = tmp_path / "history.sqlite", tmp_path / "days"
    result = collect_day(db, archive, {"github": SEARCH}, DAY1, fetch=wrong)
    assert result["coverage"]["github"]["status"] == "unavailable"
    assert result["observations"] == {}
    with pytest.raises(ValueError, match="anonymous"):
        collect_day(db, archive, {"github": SEARCH + "&access_token=unapproved"}, DAY2, fetch=wrong)
