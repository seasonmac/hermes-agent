"""Check the calendar entry and capture launcher without reaching public indexes."""

from datetime import UTC, datetime
from pathlib import Path
import plistlib

import pytest


CHANNELS = Path(__file__).resolve().parents[1] / "daily-source-channels.json"


@pytest.fixture
def state(tmp_path):
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    (root / "archive").mkdir(mode=0o700)
    for name, data in (
        ("channels.json", CHANNELS.read_bytes()),
        ("history.sqlite", b"placeholder"),
    ):
        target = root / name
        target.write_bytes(data)
        target.chmod(0o600)
    return root


def test_calendar_is_daily_and_bootstrap_does_not_start_the_capture(state):
    from schedule import render

    result = plistlib.loads(
        render(state, Path("/bin/python"), Path("/app/source"), Path("/app/runtime"))
    )
    assert result["StartCalendarInterval"] == {"Hour": 9, "Minute": 58}
    assert not result.get("RunAtLoad")
    assert not result.get("KeepAlive")
    assert result["Umask"] == 0o077
    assert result["StandardOutPath"] == str(state / "scheduler.log")
    assert result["StandardErrorPath"] == str(state / "scheduler.err")
    assert result["ProgramArguments"][:3] == ["/bin/python", "-I", "-B"]


def test_launcher_waits_for_the_first_real_date_and_passes_only_pinned_channels(state):
    from schedule import run_capture

    calls = []

    def capture(database, archive, channels, observed_utc):
        calls.append((database, archive, channels, observed_utc))
        return {"window": "accepted"}

    assert run_capture(state, datetime(2026, 11, 23, 23, 59, tzinfo=UTC), capture) == {
        "state": "awaiting_first_day"
    }
    assert not calls
    assert run_capture(state, datetime(2026, 11, 24, 1, 58, tzinfo=UTC), capture) == {
        "window": "accepted"
    }
    ((database, archive, channels, observed_utc),) = calls
    assert database == state / "history.sqlite"
    assert archive == state / "archive"
    assert observed_utc == "2026-11-24T01:58:00Z"
    assert sorted(channels) == ["github", "softwarerecs"]
    assert channels["github"].startswith("https://api.github.com/search/issues?")
    assert channels["softwarerecs"].startswith(
        "https://api.stackexchange.com/2.3/search/advanced?"
    )


def test_launcher_fails_before_capture_if_state_mode_or_pinned_query_changes(state):
    from schedule import run_capture

    def forbidden(*args):
        pytest.fail("capture was called despite an invalid schedule input")

    now = datetime(2026, 11, 24, 1, 58, tzinfo=UTC)
    state.chmod(0o755)
    with pytest.raises(ValueError, match="owner-only"):
        run_capture(state, now, forbidden)
    state.chmod(0o700)
    (state / "channels.json").write_bytes(
        CHANNELS.read_bytes().replace(b"offline", b"online")
    )
    with pytest.raises(ValueError, match="approved channel digest"):
        run_capture(state, now, forbidden)
