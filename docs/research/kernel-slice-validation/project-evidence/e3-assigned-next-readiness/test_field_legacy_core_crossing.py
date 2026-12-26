"""Exact-trigger native core corroboration stays separate from Mission settlement."""

from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import pytest

from field_legacy_core_crossing import audit_core_crossing
from gateway.delivery_ledger import compute_obligation_id
from test_field_legacy_reconciliation import history


@pytest.fixture
def core_history(tmp_path, history):
    audit, _, gateway, result = history
    path = tmp_path / "original-core.sqlite"
    chat, trigger = result["chat_id"], result["trigger_message_id"]
    with gateway.db() as db:
        db.execute("UPDATE turns SET native_session=NULL,native_turn=NULL")
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, chat_id TEXT, chat_type TEXT);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, platform_message_id TEXT, observed INT);
            CREATE TABLE delivery_obligations (obligation_id TEXT, session_key TEXT, platform TEXT, chat_id TEXT,
                                               content TEXT, state TEXT, adapter_profile TEXT);
        """)
        db.executemany("INSERT INTO sessions VALUES (?, 'feishu', ?, 'group')",
                       [("matched-session", chat), ("other-session", "other-chat")])
        db.executemany("INSERT INTO messages VALUES (NULL, ?, ?, ?, ?)", [
            ("matched-session", "user", "om_foreign", 0), ("other-session", "user", trigger, 0),
            ("matched-session", "user", trigger, 1), ("matched-session", "assistant", trigger, 0),
        ])
        for received, route, profile in (("om_foreign", chat, "default"), (trigger, "other-chat", "default"),
                                         (trigger, chat, "different-profile")):
            key, body = "session-route", "private reply text"
            obligation = compute_obligation_id(key, received, body)
            db.execute("INSERT INTO delivery_obligations VALUES (?, ?, 'feishu', ?, ?, 'delivered', ?)",
                       (obligation, key, route, body, profile))
    path.chmod(0o600)

    def check(**overrides):
        raw = path.read_bytes()
        try:
            return audit(reader=audit_core_crossing, **{"core": (path, sha256(raw).hexdigest()),
                                                        "adapter_profile": "default", **overrides})
        finally:
            assert path.read_bytes() == raw

    return check, path, chat, trigger


def test_foreign_core_rows_do_not_show_exact_trigger_or_close_hold(core_history):
    check, _, _, _ = core_history
    proof = check()
    assert proof["core"] == {"turn_inputs": {"matches": 0}, "reply_obligations": {"matches": 0, "states": {}}}
    assert proof["controller_state"] == "claimed" and proof["original_terminal_verified"] is False
    assert proof["usage"]["held_units"] == 5 and proof["usage"]["coverage_verified"] is False


def test_exact_persisted_input_and_reply_obligation_are_correlated_without_receipt(core_history):
    check, path, chat, trigger = core_history
    key, body = "session-route", "private reply text"
    obligation = compute_obligation_id(key, trigger, body)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO messages VALUES (NULL, 'matched-session', 'user', ?, 0)", (trigger,))
        db.execute("INSERT INTO delivery_obligations VALUES (?, ?, 'feishu', ?, ?, 'delivered', 'default')",
                   (obligation, key, chat, body))
    proof = check()
    assert proof["core"] == {
        "turn_inputs": {"matches": 1}, "reply_obligations": {"matches": 1, "states": {"delivered": 1}},
    }
    assert proof["controller_state"] == "claimed" and proof["original_terminal_verified"] is False
    assert proof["usage"]["held_units"] == 5
    assert all(value not in json.dumps(proof) for value in (key, body, chat, trigger, obligation))
    with pytest.raises(ValueError):
        check(core=(path, "0" * 64))


def test_missing_historical_tables_are_reported_as_unavailable(core_history):
    check, path, _, _ = core_history
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE messages")
        db.execute("DROP TABLE delivery_obligations")
    proof = check()
    assert proof["core"] == {"turn_inputs": None, "reply_obligations": None}
