"""Exercise the original Office tool pair after the installed pair changes."""

from hashlib import sha256
import json
import sys
from zipfile import ZipFile

import pytest

from collab_runtime.store import digest
import private_office_acceptance as acceptance
import private_office_file_semantics as semantics
import private_office_fixture as fixture


def _projection(text):
    return [[{"text": text, "bold": True, "italic": False}]]


def test_archived_office_pair_keeps_the_same_proof_after_both_tools_change(tmp_path, monkeypatch):
    live = tmp_path / "live"
    live.mkdir()
    paths = {key: live / path.name for key, path in acceptance.DRIVER_PATHS.items()}
    originals = {key: path.read_bytes() for key, path in acceptance.DRIVER_PATHS.items()}
    for key, path in paths.items():
        path.write_bytes(originals[key])
    monkeypatch.setattr(acceptance, "DRIVER_PATHS", paths)
    pins = acceptance.freeze_tools(tmp_path)
    assert pins == {key: sha256(raw).hexdigest() for key, raw in originals.items()}

    advertised = _projection("Visible")
    item = {"file_io": True, "office_formats": ["docx", "odt"],
            "input": json.dumps(advertised), "expected": json.dumps(advertised)}
    hidden = _projection("Independent é")
    row = {"case_id": "hidden-case", "fixture_id": "opaque-fixture",
           "input": hidden, "expected": hidden}

    # A live update changes the parser namespace the archived writer would otherwise import.
    paths["office_parser_sha256"].write_bytes(originals["office_parser_sha256"] + b'\nCT = "urn:live:update"\n')
    paths["office_fixture_sha256"].write_bytes(originals["office_fixture_sha256"] + b"\nMAX_PARAGRAPHS = 0\n")
    monkeypatch.setattr(semantics, "CT", "urn:live:update")
    monkeypatch.setattr(fixture, "MAX_PARAGRAPHS", 0)
    assert acceptance.freeze_tools(tmp_path) != pins

    tools = acceptance.load_tools(tmp_path, pins)
    assert tools.pins == pins
    assert tools.parser is not semantics and tools.writer is not fixture
    assert sys.modules[semantics.__name__] is semantics and sys.modules[fixture.__name__] is fixture
    assert acceptance.examples(item, tools=tools) == [digest(advertised)] * 2
    raw, authority, oracle = acceptance.fixture_case(
        row, item["office_formats"], {digest(advertised)}, tools=tools,
    )
    assert tools.parser.inspect(raw, "docx") == hidden
    assert authority["fixture"]["sha256"] == sha256(raw).hexdigest()
    assert authority["expected"] == {"format": "odt", "projection_sha256": digest(hidden),
                                     "parser_sha256": pins["office_parser_sha256"]}
    assert oracle == (digest(hidden), digest(hidden))


@pytest.mark.parametrize("archive_damage", ["missing", "changed", "link"])
def test_office_replay_rejects_non_authoritative_archive_even_if_live_matches(tmp_path, archive_damage):
    pins = acceptance.freeze_tools(tmp_path)
    path = tmp_path / "browser-drivers" / (pins["office_parser_sha256"] + ".py")
    raw = path.read_bytes()
    if archive_damage == "changed":
        path.write_bytes(raw + b"\n")
    else:
        path.unlink()
        if archive_damage == "link":
            same_bytes = tmp_path / "same-bytes.py"
            same_bytes.write_bytes(raw)
            path.symlink_to(same_bytes)

    with pytest.raises(ValueError, match="office tool archive"):
        acceptance.load_tools(tmp_path, pins)


def test_office_pack_backend_failure_is_technical_even_with_valid_native_projection(tmp_path, monkeypatch):
    tools = acceptance.load_tools(tmp_path, acceptance.freeze_tools(tmp_path))
    row = {"case_id": "hidden", "fixture_id": "opaque", "input": _projection("Input"),
           "expected": _projection("Output")}

    def unavailable(*_args, **_kwargs):
        raise ValueError("fixture compressor is unavailable")

    monkeypatch.setattr(ZipFile, "writestr", unavailable)
    with pytest.raises(RuntimeError, match="office fixture writer failed"):
        acceptance.fixture_case(row, ["docx", "odt"], set(), tools=tools)
