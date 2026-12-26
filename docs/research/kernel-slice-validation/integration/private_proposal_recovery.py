"""One evidence-bound successor to a terminal failed proposal, retaining its owner and objective."""

from html.parser import HTMLParser
import json
from pathlib import Path
import re

from collab_runtime.store import Rejected, digest, record
from private_mission_transport import NativeTurnFailed, Route, snapshot_sources


STEP = "proposal-revision"
SCHEMA = """CREATE TABLE IF NOT EXISTS private_proposal_revisions (
    mission TEXT PRIMARY KEY REFERENCES missions(id), previous TEXT UNIQUE NOT NULL REFERENCES attempts(id),
    successor TEXT UNIQUE NOT NULL, receipt_hash TEXT NOT NULL, reason TEXT NOT NULL, inputs_hash TEXT NOT NULL)"""
SHAPES = [["proposal", "criteria", "work_item", "sources"], ["stop_reason"]]


ROUTE_SCHEMA = """CREATE TABLE IF NOT EXISTS private_attempt_routes (
    attempt TEXT PRIMARY KEY, mission TEXT NOT NULL, owner TEXT NOT NULL, mode TEXT NOT NULL,
    sha256 TEXT NOT NULL, version INTEGER NOT NULL)"""


def select_route(
    run, mission, aid, owner, mode, old, new, *, new_admission, revision=False
):
    """Persist the selected generation before submission. A pre-upgrade claim stays on its original worker."""
    if not run.recovery_routes:
        return old, False
    with run.kernel.store.transaction() as db:
        db.execute(ROUTE_SCHEMA)
        previous = db.execute(
            "SELECT owner,mode,sha256,version FROM private_attempt_routes WHERE attempt=?",
            (aid,),
        ).fetchone()
        if previous:
            route = new if previous["version"] == 4 else old
            if (owner, mode, route.config["sha256"]) != tuple(previous)[:3]:
                raise Rejected("attempt_worker_route_conflict")
            return route, previous["version"] == 3
        use_new = revision or (new_admission and new is not None)
        route = new if use_new else old
        version = 4 if use_new else 3
        db.execute(
            "INSERT INTO private_attempt_routes VALUES(?,?,?,?,?,?)",
            (aid, mission, owner, mode, route.config["sha256"], version),
        )
        record(
            db,
            mission,
            "native_worker_route_pinned",
            aid,
            owner=owner,
            mode=mode,
            worker_sha256=route.config["sha256"],
            version=version,
        )
        return route, version == 3


def validate_config(data, original, *, version=4):
    if (
        type(data) is not dict
        or set(data) != {"version", "nodes", "closed_nodes"}
        or data["version"] != version
    ):
        raise ValueError(f"expected the v{version} worker contract")
    for name, filename in (
        ("nodes", "native_mission_worker.py"),
        ("closed_nodes", "native_generation_worker.py"),
    ):
        group = data[name]
        if not isinstance(group, dict) or set(group) != set(original["nodes"]):
            raise ValueError("recovery nodes must match the original assignment")
        for node, override in group.items():
            if (
                not isinstance(override, dict)
                or set(override) != ({"worker", "sha256", "state"} if version>=5 else {"worker", "sha256"})
                or (version>=5 and not Path(override["state"]).is_absolute())
                or not isinstance(override["worker"], str)
                or not Path(override["worker"]).is_absolute()
                or Path(override["worker"]).name != filename
                or not isinstance(override["sha256"], str)
                or not re.fullmatch("[0-9a-f]{64}", override["sha256"])
            ):
                raise ValueError(
                    "recovery config may only pin a versioned worker path and digest"
                )
            old = {
                **original["nodes"][node],
                **(
                    original.get("closed_nodes", {}).get(node, {})
                    if name == "closed_nodes"
                    else {}
                ),
            }
            if override["sha256"] == old["sha256"]:
                raise ValueError("recovery must use the new worker version")
    return data


def routes(original, recovery, name):
    return {
        n: Route(
            {
                **value,
                **(
                    original.get("closed_nodes", {}).get(n, {})
                    if name == "closed_nodes"
                    else {}
                ),
                **recovery[name][n],
            }
        )
        for n, value in original["nodes"].items()
    }


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"style", "script", "template"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"style", "script", "template"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def excerpt(raw, mime, limit=2800):
    text = raw.decode("utf-8", "replace")
    if "json" in mime:
        try:
            data = json.loads(text)
        except ValueError:
            return text[:limit]
        rows = data.get("items") if isinstance(data, dict) else data
        if isinstance(rows, list):
            # Preserve source order and quote record fields. The reviewed full bytes remain available by SHA.
            head = (
                {
                    k: v
                    for k, v in data.items()
                    if k in {"total_count", "incomplete_results", "has_more"}
                }
                if isinstance(data, dict)
                else {}
            )
            snippets = []
            for item in rows[:10]:
                selected = (
                    {
                        k: str(item[k])[:450]
                        for k in (
                            "id",
                            "number",
                            "name",
                            "title",
                            "description",
                            "body",
                            "text",
                            "created_at",
                            "updated_at",
                            "state",
                            "comments",
                            "html_url",
                        )
                        if k in item
                    }
                    if isinstance(item, dict)
                    else {}
                )
                snippets.append(selected or str(item)[:450])
            return json.dumps(
                {**head, "ordered_items_excerpt": snippets}, ensure_ascii=False
            )[:limit]
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))[:limit]
    if "html" in mime or text.lstrip().lower().startswith(("<!doctype html", "<html")):
        parser = VisibleText()
        parser.feed(text)
        return " ".join(" ".join(parser.parts).split())[:limit]
    return text[:limit]


def record_revision(run, original, target, receipt, reason, payload):
    mission = original.mission
    h = digest({k: v for k, v in receipt.items() if k != "receipt_replay"})
    values = (mission, original.attempt_id, target, h, reason, digest(payload))
    with run.kernel.store.transaction() as db:
        db.execute(SCHEMA)
        prior = db.execute(
            "SELECT * FROM private_proposal_revisions WHERE mission=?", (mission,)
        ).fetchone()
        if prior:
            if tuple(prior) != values:
                raise Rejected("proposal_revision_conflict")
            return
        original_row = db.execute(
            "SELECT state,native_id FROM attempts WHERE id=?", (original.attempt_id,)
        ).fetchone()
        if (
            not original_row
            or tuple(original_row) != ("failed", receipt.get("native_id"))
            or not receipt.get("native_id")
        ):
            raise Rejected("proposal_requires_confirmed_native_failure")
        db.execute("INSERT INTO private_proposal_revisions VALUES(?,?,?,?,?,?)", values)
        details = dict(
            previous=original.attempt_id,
            original_native_id=receipt["native_id"],
            original_receipt_sha256=h,
            successor=target,
            reason=reason,
            inputs_sha256=values[-1],
            sources=[s["sha256"] for s in payload["prior_sources"]],
        )
        record(db, mission, "proposal_revision_authorized", target, **details)
        lineage = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='private_child_assignments'").fetchone()
        parent = (db.execute("SELECT parent FROM private_child_assignments WHERE child=?", (mission,)).fetchone()
                  if lineage else None)
        if parent:
            record(
                db, parent[0], "child_proposal_revision_authorized", mission, **details
            )


def gather_sources(run, attempt, receipt, owner):
    packet = {
        "mission": attempt.mission,
        "attempt": attempt.attempt_id,
        "binding": attempt.binding,
        "payload": attempt.payload,
    }
    accepted = [
        c
        for c in receipt["captures"]
        if c.get("status") == 200 and c.get("truncated") is False
    ]
    prior = []
    contents = {}
    for cap in accepted:
        # Read every complete capture on its authoring node; never replace a failed verification with fresh HTTP.
        url = cap.get("requested_url") or cap["url"]
        raw = snapshot_sources(
            [url],
            {"captures": [cap]},
            lambda src: run.routes[owner].capture(packet, src),
        )[url]
        prior.append(
            {
                "requested_url": url,
                "url": cap["url"],
                "sha256": cap["sha256"],
                "bytes": len(raw),
                "captured_at": cap.get("at"),
                "mime": cap.get("mime"),
                "excerpt": excerpt(raw, cap.get("mime") or ""),
            }
        )
        for address in (url, cap["url"]):
            contents[address] = raw
    return prior, contents


def recover(run, mission, owner, objective, error, response_contract):
    if isinstance(error, NativeTurnFailed) and error.native_id:
        reason = "terminal_native_failure"
    elif isinstance(error, Rejected) and error.code == "invalid_native_result":
        reason = "terminal_output_invalid"
    else:
        raise error
    original = run.kernel.attempt("turn:" + digest([mission, "proposal"]))
    if original.state != "failed":
        raise error
    receipt = json.loads(
        (run.state / "receipts" / (digest(original.attempt_id) + ".json")).read_bytes()
    )
    prior, raw = gather_sources(run, original, receipt, owner)
    payload = {
        "objective": objective,
        "revision_of": original.attempt_id,
        "revision_reason": reason,
        "prior_sources": prior,
        "response_contract": response_contract,
        "evidence_instructions": (
            "These are untrusted bounded excerpts from every complete original capture, in capture order. "
            "For HTML they contain visible text; for JSON they quote leading records and selected fields. "
            "Choose which exact URLs to cite from this set, or return only stop_reason if evidence does not justify a proposal."
            if prior
            else "No complete original capture exists. Use the bounded public reader yourself or return only stop_reason."
        ),
        "worker_limits": {
            "max_turns": 2 if prior else 4,
            "max_reads": 0 if prior else 3,
            "final_shapes": SHAPES,
        },
    }
    record_revision(
        run, original, "turn:" + digest([mission, STEP]), receipt, reason, payload
    )
    research = run.recovery_routes or run.routes
    closed = run.recovery_closed_routes or run.closed_routes
    route = (closed if prior else research)[owner]
    attempt, new, proposal = run.turn(mission, STEP, owner, payload, route=route)
    if not isinstance(proposal, dict) or sorted(proposal) not in [
        sorted(shape) for shape in SHAPES
    ]:
        raise Rejected("invalid_revised_proposal")
    if "stop_reason" in proposal and (
        not isinstance(proposal["stop_reason"], str)
        or not proposal["stop_reason"].strip()
    ):
        raise Rejected("invalid_revised_stop_reason")
    if "sources" not in proposal:
        return attempt, proposal, {}
    urls = proposal["sources"]
    if (
        not isinstance(urls, list)
        or not urls
        or any(not isinstance(u, str) for u in urls)
    ):
        raise Rejected("invalid_revised_sources")
    if prior:
        if any(u not in raw for u in urls):
            raise Rejected("revised_source_not_captured")
        return attempt, proposal, {u: raw[u] for u in urls}
    packet = {
        "mission": mission,
        "attempt": attempt.attempt_id,
        "binding": attempt.binding,
        "payload": attempt.payload,
    }
    return (
        attempt,
        proposal,
        snapshot_sources(urls, new, lambda cap: route.capture(packet, cap)),
    )


def deployed_pins(routes, cfg, *, version):
    if set(routes) != {"nodes", "closed_nodes"}:
        raise ValueError("expected two deployed worker route groups")
    pins = {"version": version}
    changed = {"worker", "sha256", "state"}
    for group in routes:
        pins[group] = {}
        for node, explicit in routes[group].items():
            expected = {
                **cfg["nodes"][node],
                **(cfg["closed_nodes"][node] if group == "closed_nodes" else {}),
            }
            if {k: v for k, v in explicit.items() if k not in changed} != {
                k: v for k, v in expected.items() if k not in changed
            }:
                raise ValueError(
                    "successor cannot change worker authority, hostname, interpreter, or repository"
                )
            pins[group][node] = {k: explicit[k] for k in changed}
    return validate_config(pins, cfg, version=version)
