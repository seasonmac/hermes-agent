"""Find exact legacy Feishu input and delivery anchors in a retained stock core snapshot."""

from collections import Counter
from contextlib import ExitStack
import sqlite3

from field_legacy_reconciliation import (
    _controller_claim, _digest, _gateway_result, _snapshot, _terminal_matches, _usage,
)
from gateway.delivery_ledger import compute_obligation_id


def _input_rows(db, chat, trigger):
    count = db.execute(
        """SELECT count(*) FROM messages m JOIN sessions s ON s.id=m.session_id
           WHERE m.platform_message_id=? AND m.role='user' AND m.observed=0
             AND s.source='feishu' AND s.chat_type='group' AND s.chat_id=?""",
        (trigger, chat),
    ).fetchone()[0]
    return {"matches": count}


def _delivery_rows(db, chat, trigger, adapter_profile):
    rows = db.execute(
        """SELECT obligation_id,session_key,content,state FROM delivery_obligations
           WHERE platform='feishu' AND chat_id=? AND adapter_profile=?""",
        (chat, adapter_profile),
    )
    states = Counter(state for identifier, route, content, state in rows
                     if identifier == compute_obligation_id(route, trigger, content))
    if states.keys() - {"pending", "attempting", "failed", "delivered", "abandoned"}:
        raise ValueError("unrecognized stock delivery state")
    return {"matches": sum(states.values()), "states": dict(states)}


def audit_core_crossing(*, controller, gateway, core, mission, attempt, trigger, node, roster_sha256, adapter_profile):
    """Read only separately sealed snapshots from the original controller and Gateway.

    The caller binds the core snapshot to the original Mac launch profile and
    the adapter label to the receiving app. Missing and pruned stock records
    leave the history unknown. A matching stock record corroborates passage
    through that layer. Legacy result and fee proof keep their original rules.
    """
    if node != "mac" or not isinstance(adapter_profile, str) or not adapter_profile.strip():
        raise ValueError("expected the original Mac Feishu adapter scope")
    try:
        with ExitStack() as stack:
            ledger, native, stock = (_snapshot(ref, stack) for ref in (controller, gateway, core))
            claim, route, sender = _controller_claim(ledger, mission, attempt, trigger, node, roster_sha256)
            result, facts, _ = _gateway_result(native, claim, trigger, route, sender)
            if not facts["callback_retained"] or not facts["turn_retained"]:
                raise ValueError("original Feishu trigger and attempt are not both retained")
            terminal = _terminal_matches(ledger, claim, result, trigger)
            tables = {row["name"] for row in stock.execute("PRAGMA main.table_list") if row["type"] == "table"}
            chat = route["chat_id"]
            inputs = _input_rows(stock, chat, trigger) if {"sessions", "messages"} <= tables else None
            deliveries = (_delivery_rows(stock, chat, trigger, adapter_profile)
                          if "delivery_obligations" in tables else None)
            return {
                "schema": "hermes-legacy-feishu-core-crossing-v1",
                "attempt_sha256": _digest(attempt), "trigger_sha256": _digest(trigger),
                "core": {"turn_inputs": inputs, "reply_obligations": deliveries},
                "controller_state": claim["state"], "original_terminal_verified": result is not None,
                "controller_terminal_verified": terminal, "usage": _usage(ledger, claim, terminal),
                "source_sha256": {"controller": controller[1], "gateway": gateway[1], "core": core[1]},
            }
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error) as error:
        raise ValueError("missing or inconsistent sealed legacy core evidence") from error
