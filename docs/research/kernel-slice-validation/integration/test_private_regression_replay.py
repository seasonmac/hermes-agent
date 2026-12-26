from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest

import private_html_smoke as browser


def test_source_payload_pin_mismatch_stops_import(tmp_path):
    import private_regression_replay as regression

    with sqlite3.connect(tmp_path / "ledger.sqlite") as db:
        db.execute("create table attempts(step, payload, payload_hash, state)")
        db.execute("insert into attempts values(?, ?, ?, ?)",
                   ("final-independent-qa-disposition", "{}", "a" * 64, "completed"))
    with pytest.raises(ValueError, match="payload"):
        regression.freeze(tmp_path, "f" * 64, "a" * 64)


@pytest.mark.skipif(not Path(browser.CHROME).is_file(), reason="requires Chrome")
def test_visible_full_text_and_large_input_are_replayed_on_candidate(tmp_path):
    import private_regression_replay as regression

    html = tmp_path / "echo.html"
    html.write_text("""<textarea id=i></textarea><button onclick="o.replaceChildren(i.value)">Show</button>
                       <pre id=o style="min-height:1em">initial</pre>""")
    key = sha256(html.read_bytes()).hexdigest()
    fixture = "x" * 1048580
    cases = [
        {"name":"literal", "input":{"text":"ok"}, "expect":{"equals":"ok"}},
        {"name":"truncated", "input":{"text":"x" * 351}, "expect":{"equals":"x" * 350}},
        {"name":"large", "input":{"repeat":"x","count":len(fixture)},
         "expect":{"length":len(fixture), "sha256":sha256(fixture.encode()).hexdigest()}},
    ]
    for case in cases:
        case.update(field="#i", button="button", output="#o")
    suite = {"cases":cases, "peer":{"steps":[], "segments":[]}, "sources":{}}
    suite["suite_sha256"] = regression.fingerprint(suite)
    out = regression.replay(suite, html, key, tmp_path / "proof")
    assert out["artifact_sha256"] == key
    assert [c["passed"] for c in out["checks"]] == [True, False, True]
    assert out["passed"] is False
    proof = Path(out["receipt_path"]).read_bytes()
    assert sha256(proof).hexdigest() == out["receipt_sha256"]
    assert json.loads(proof)["checks"] == out["checks"]
    with pytest.raises(ValueError, match="artifact"):
        regression.replay(suite, html, "0" * 64, tmp_path / "wrong")
