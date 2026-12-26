"""Feishu outbound mentions follow changes to the configured roster."""

import json
import os

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.feishu.adapter import FeishuAdapter


def _write_roster(path, **agents):
    path.write_text(json.dumps({
        "agents": {name: {"name": name, "bot_id": bot_id} for name, bot_id in agents.items()},
    }), encoding="utf-8")


@pytest.fixture
def mention_roster(tmp_path):
    path = tmp_path / "roster.json"
    _write_roster(path, Analyst="ou_old", Researcher="ou_research")
    adapter = FeishuAdapter(PlatformConfig(extra={"mention_roster_path": str(path)}))
    return adapter, path


def test_format_message_reloads_edited_mention_roster(mention_roster):
    adapter, path = mention_roster
    assert adapter.format_message("@Analyst @Researcher") == (
        '<at user_id="ou_old">Analyst</at> <at user_id="ou_research">Researcher</at>'
    )
    stat = path.stat()
    _write_roster(path, Analyst="ou_new", Editor="ou_editor")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))

    assert adapter.format_message("@Analyst @Researcher @Editor") == (
        '<at user_id="ou_new">Analyst</at> @Researcher <at user_id="ou_editor">Editor</at>'
    )


@pytest.mark.parametrize(("replace", "expected"), [
    pytest.param(True, '<at user_id="ou_replacement">Analyst</at>', id="replaced"),
    pytest.param(False, "@Analyst", id="removed"),
])
def test_format_message_follows_mention_roster_file(mention_roster, replace, expected):
    adapter, path = mention_roster
    assert adapter.format_message("@Analyst") == '<at user_id="ou_old">Analyst</at>'
    if replace:
        stat = path.stat()
        replacement = path.with_suffix(".new")
        _write_roster(replacement, Analyst="ou_replacement")
        os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        replacement.replace(path)
    else:
        path.unlink()

    assert adapter.format_message("@Analyst") == expected


@pytest.mark.parametrize("invalid_roster", [
    pytest.param([], id="non-object-roster"),
    pytest.param({"agents": [1]}, id="non-object-agents"),
])
def test_format_message_ignores_invalid_roster_and_recovers(mention_roster, invalid_roster):
    adapter, path = mention_roster
    assert adapter.format_message("@Analyst") == '<at user_id="ou_old">Analyst</at>'

    replacement = path.with_suffix(".new")
    replacement.write_text(json.dumps(invalid_roster), encoding="utf-8")
    replacement.replace(path)
    assert adapter.format_message("@Analyst") == "@Analyst"

    _write_roster(replacement, Analyst="ou_fixed")
    replacement.replace(path)
    assert adapter.format_message("@Analyst") == '<at user_id="ou_fixed">Analyst</at>'
