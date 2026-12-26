"""Run one approved human Mission on an isolated ordinary Feishu bridge."""

import argparse
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time


RELEASE = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"
LEAD = "default"
PEER = "reverse-engineering"
CONFIG_FIELDS = {"database", "port", "lead", "budget", "reserve", "nodes", "pilot"}
NODE_FIELDS = {"app_id", "chat_id", "token", "self_ids", "peer_mention_id", "peer_sender_ids", "operator_ids"}
PILOT_FIELDS = {"mission_id", "goal", "operator_open_id", "chat_id", "thread_id", "expires_at"}


def _release(path):
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("expected the absolute cold-built controller directory")
    tree = sha256()
    members = sorted(path.rglob("*"), key=lambda item: item.relative_to(path).as_posix())
    for member in members:
        mode = member.lstat().st_mode
        if stat.S_ISREG(mode):
            tree.update(member.relative_to(path).as_posix().encode() + b"\0" + sha256(member.read_bytes()).digest())
        elif not stat.S_ISDIR(mode):
            raise ValueError("controller package contains a nonregular entry")
    if tree.hexdigest() != RELEASE:
        raise ValueError("controller package differs from the sealed release")
    sys.path.insert(0, str(path))


def _private(path, file_type):
    if path.resolve() != path:
        raise ValueError("expected an absolute canonical pilot path")
    info = path.lstat()
    if not file_type(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("expected owner-private pilot state and configuration")
    if file_type is stat.S_ISREG and info.st_nlink != 1:
        raise ValueError("expected a dedicated pilot file")


def _members(value, keys):
    return isinstance(value, dict) and value.keys() == keys


def _native(value, prefix):
    return isinstance(value, str) and re.fullmatch(prefix + r"_[a-zA-Z0-9]{1,508}", value) is not None


def _pilot(config, start):
    if not _members(config, CONFIG_FIELDS) or config["lead"] != LEAD or not _members(config["nodes"], {LEAD, PEER}):
        raise ValueError("expected the isolated two-profile pilot configuration")
    pilot = config["pilot"]
    if not _members(pilot, PILOT_FIELDS):
        raise ValueError("expected one explicit pilot contract")
    mission, goal = pilot["mission_id"], pilot["goal"]
    if not isinstance(mission, str) or not isinstance(goal, str) or goal != goal.strip():
        raise ValueError("invalid canonical Mission goal")
    text = f"[Mission {mission}] {goal}"
    parsed = start.fullmatch(text)
    if parsed is None or parsed.groups() != (mission, goal) or len(text) > 65536:
        raise ValueError("invalid canonical Mission frame")
    if (not _native(pilot["chat_id"], "oc") or not _native(pilot["thread_id"], "omt")
            or not _native(pilot["operator_open_id"], "ou")
            or type(pilot["expires_at"]) is not int or pilot["expires_at"] <= 0):
        raise ValueError("expected a native room, topic, operator and explicit UTC expiry")
    port, budget, reserve = config["port"], config["budget"], config["reserve"]
    if (not isinstance(config["database"], str) or type(port) is not int or not 1 <= port <= 65535 or type(reserve) is not int
            or type(budget) is not int or not 0 < budget == 4 * reserve < 2**63):
        raise ValueError("expected a dedicated loopback port and four turn reservations")
    _roster(config["nodes"], pilot)
    return text


def _roster(nodes, pilot):
    for identity, peer in ((LEAD, PEER), (PEER, LEAD)):
        node, other = nodes[identity], nodes[peer]
        if not _members(node, NODE_FIELDS) or not _members(other, NODE_FIELDS):
            raise ValueError("expected the two exact native gateway routes")
        operators = [pilot["operator_open_id"]] if identity == LEAD else []
        if (node["chat_id"] != pilot["chat_id"] or node["operator_ids"] != operators
                or not _native(node["app_id"], "cli") or not _native(node["peer_mention_id"], "ou")
                or node["peer_sender_ids"] != [other["app_id"]]):
            raise ValueError("pilot route differs from the receiving app, topic room or operator")
        self_ids = node["self_ids"]
        if (not isinstance(self_ids, list) or not self_ids
                or not all(_native(value, "ou") or value == node["app_id"] for value in self_ids)):
            raise ValueError("expected the receiving app's native mention identities")
        if (not isinstance(node["token"], str) or not 32 <= len(node["token"]) <= 65536
                or not node["token"].strip()):
            raise ValueError("expected a private bearer for each gateway")
    if any(nodes[LEAD][field] == nodes[PEER][field] for field in ("app_id", "token")):
        raise ValueError("expected two independent native gateway identities")


def _bind_database(path, contract_hash):
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        _private(path, stat.S_ISREG)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pilot_contract'").fetchone()
            if not exists:
                raise ValueError("database does not belong to this pilot")
            if db.execute("SELECT scope_hash FROM pilot_contract").fetchall() != [(contract_hash,)]:
                raise ValueError("pilot contract differs from the existing ledger")
    else:
        os.close(fd)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE pilot_contract (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), scope_hash TEXT NOT NULL)""")
            db.execute("INSERT INTO pilot_contract VALUES (1,?)", (contract_hash,))


def _bridge(base, config, frame):
    pilot = config["pilot"]

    def in_topic(data):
        return (data.get("thread_id") == pilot["thread_id"]
                and _native(data.get("message_id"), "om")
                and _native(data.get("parent_id"), "om"))

    class PilotBridge(base):
        def _authorize_human_start(self, db, node, data, mission, goal):
            if (data["sender_id"] != pilot["operator_open_id"] or data["text"] != frame
                    or not super()._authorize_human_start(db, node, data, mission, goal)):
                return False
            # The original claim writes this receipt under the same BEGIN IMMEDIATE.
            original = db.execute(
                "SELECT trigger FROM feishu_turns WHERE mission=? AND kind='plan'", (mission,),
            ).fetchone()
            return original["trigger"] == data["message_id"] if original else time.time() < pilot["expires_at"]

        def inbound(self, node, data):
            route = self.nodes[node]
            if data.get("chat_id") != route["chat_id"] or data.get("receiving_app_id") != route["app_id"]:
                return {"action": "pass"}
            if not in_topic(data):
                return {"action": "ignore"}
            return super().inbound(node, data)

        def fulfill(self, node, data):
            if not in_topic(data):
                return {"projection": None}
            return super().fulfill(node, data)

    return PilotBridge(config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-dir", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("operation", choices=["serve"])
    args = parser.parse_args()
    try:
        _release(args.release_dir)
        # A later restart verifies the same source tree byte-for-byte.
        sys.dont_write_bytecode = True
        from collab_runtime.feishu_bridge import Bridge, START, server
        from collab_runtime.store import digest
        from private_feishu_service import private_json

        _private(args.config.parent, stat.S_ISDIR)
        _private(args.config, stat.S_ISREG)
        config = private_json(args.config)
        frame = _pilot(config, START)
        database = Path(config["database"])
        if database.parent != args.config.parent:
            raise ValueError("database must share the dedicated pilot config directory")
        _bind_database(database, digest([RELEASE, config]))
        with server(_bridge(Bridge, config, frame), config["port"]) as http:
            http.serve_forever()
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
