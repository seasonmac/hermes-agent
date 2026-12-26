"""Offline source-credit contracts for sealed E3 evidence."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest


HEAD = Path(__file__).resolve().parents[2]


def _digest(raw):
    return sha256(raw).hexdigest()


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _write(path, value):
    path.write_bytes(_encode(value))
    return path, _digest(path.read_bytes())


def _modules(monkeypatch):
    monkeypatch.syspath_prepend(str(HEAD / "integration"))
    monkeypatch.syspath_prepend(str(HEAD.parents[3] / "collaboration-runtime/src"))
    import field_source_audit
    return field_source_audit


def test_historical_b_has_no_source_credit(monkeypatch):
    archive = HEAD / "unseen-text-windows/field-evidence"
    settlement = json.loads((archive / "settlement.json").read_bytes())
    original = archive / "B-cold.json"
    pin = settlement["verification_seals_sha256"]["field-evidence/B-cold.json"]
    result = _modules(monkeypatch).audit_source_window(label="B", cold=(original, pin))
    assert result["credited_packages"] == []
    assert result["scope"] == "no_native_private_preflight"


def _source_rows(label):
    plan = json.loads(Path(__file__).with_name("preregistration.json").read_bytes())
    source = next(row["index"] for row in plan["windows"] if row["id"] == label)
    if label == "A":
        primary = "https://api.github.com/repos/org/app/issues/1"
        url = "https://github.com/org/app/issues/"
        key = "gh:org/app:"
        renderer = "github_frozen_issue_index_v1"
        rows = [{"html_url": url + str(n), "id": n, "title": f"Issue {n}", "url": primary[:-1] + str(n)}
                for n in range(1, 7)]
    else:
        primary = "https://api.stackexchange.com/2.3/questions/1?site=softwarerecs&filter=withbody"
        url = "https://softwarerecs.stackexchange.com/q/"
        key = "se:softwarerecs:"
        renderer = "stackexchange_question_index"
        rows = [{"link": url + str(n), "question_id": n, "title": f"Question {n}"} for n in range(1, 7)]
    return source, primary, key, renderer, rows


def _older_a(path, archived, cold, primary):
    root = archived / "window-A"
    root.mkdir()
    with closing(sqlite3.connect(root / "mission.sqlite")) as db:
        db.execute("CREATE TABLE prior(id INTEGER)")
    record = dict(mission="window-A", proposals=[dict(child="older-child", investigation={"primary_record": primary})])
    _write(root / "group-round-result.json", record)
    inventory = _write(path / "a-inventory.json", {
        p.relative_to(archived).as_posix(): _digest(p.read_bytes()) for p in root.rglob("*") if p.is_file()
    })
    old = json.loads(cold[0].read_bytes())
    old.update(mission="window-A", independently_audited_projects=[], audited_round_summaries=[],
               group_rounds={"results": [{"mission": "window-A", "sha256": _digest(_encode(record))}]})
    return dict(cold=_write(path / "a-cold.json", old), archive_root=archived,
                inventory_path=inventory[0], inventory_sha256=inventory[1])


def _fixture(path, damage, *, label="A"):
    from native_mission_worker import INDEX_VIEW_RENDERERS
    from private_mission_transport import identity, submission_receipt_digest

    source, primary, key, renderer, rows = _source_rows(label)
    identity_key = key + "1"
    request = _digest(identity_key.encode())
    original_mission = "window-" + label
    mission = original_mission + ".r1" if damage == "previous-round" else original_mission
    child, revision, attempt = "child-" + label, "original-revision", "planner-" + label
    package, browser = _digest(b"bundle bytes"), _digest(b"browser receipt")
    lead = "mac"
    worker, closed = _digest(b"original worker"), _digest(b"closed worker")
    release = _digest(b"original controller")
    route = {"hostname": "original-mac", "sha256": worker, "state": "/original/worker"}
    template = {"nodes": {"mac": route, "ubuntu": {"sha256": worker}},
                "closed_nodes": {node: {"sha256": closed} for node in ("mac", "ubuntu")},
                "public_request_channels": [{"url": source}], "lead": lead, "planner_research": True}
    goal = "【测试】Choose independently."
    contract = dict(template, mission=mission, goal=goal)
    archived = path / "private-runs"
    root_window = archived / original_mission
    window = root_window / "opportunity-round-1" if damage == "previous-round" else root_window
    (window / "receipts").mkdir(parents=True)
    frozen = {"items": rows}
    frozen_ref = _write(path / f"{label}.json", frozen)
    frozen_get = _write(path / f"{label}-source-receipt.json", dict(
        requested_url=source, final_url=source, status=200, truncated=False, body_sha256=frozen_ref[1],
    ))
    members = [_digest((key + str(n)).encode()) for n in range(1, 7)]
    historical = [request] if damage == "previous" else [_digest(b"prior record")]
    history = _write(path / "history.json", historical)
    source_preflight = _write(path / "source-preflight.json", dict(
        provided_archived_capture_preflight_passed=True, fresh_member_non_overlap_verified=True,
        prior_primary_exclusions=len(historical), prior_primary_set_sha256=_digest("\n".join(historical).encode()),
        windows={label: dict(body_sha256=frozen_ref[1], bytes=frozen_ref[0].stat().st_size, members_sha256=members,
                            first_page_count=6, candidate_worker_projected_members=6,
                            http_response_receipt_sha256=frozen_get[1])},
    ))
    deployment = _write(path / "deployment.json", dict(
        controller_release=release, local_and_single_remote_public_worker={
            node: dict(source_sha256=worker, closed_worker_sha256_unchanged=closed) for node in ("mac", "ubuntu")},
    ))
    template_ref = _write(path / "template.json", template)
    launch = _write(path / "launch.json", dict(
        controller_release=release, original_marked_goal=goal, original_marked_goal_sha256=_digest(goal.encode()),
        deployment_intent_sha256=deployment[1], source_preflight_outcome_sha256=source_preflight[1],
        assigned_worker_sha256=worker, order=["A", "B"], maximum_starts=2,
        windows=[dict(label=side, mission="window-" + side,
                      require_terminal_window=None if side == "A" else "A") | (dict(
            template_sha256=template_ref[1], membership_sha256=_digest(_encode(members)), members=6,
            exact_start_count=1, exact_index_receipt_sha256=frozen_get[1], index_body_sha256=frozen_ref[1],
        ) if side == label else {}) for side in ("A", "B")],
    ))
    runtime = _write(path / "runtime.json", dict(
        controller_authenticated=True, release=release,
        **{node: dict(workers=[worker, closed], feishu="connected") for node in ("mac", "ubuntu")},
    ))
    archive_sources, archive_excerpts = path / "native-indexes", path / "excerpt-annex"
    for directory in (archive_sources, archive_excerpts):
        directory.mkdir(mode=0o700)
    indexes = archive_sources / frozen_ref[1]
    indexes.write_bytes(frozen_ref[0].read_bytes())
    rendered = INDEX_VIEW_RENDERERS[renderer](source, frozen_ref[0].read_text(), frozen, False).encode()
    if damage == "projection":
        altered = json.loads(rendered)
        altered["rows"].pop(0)
        rendered = _encode(altered)
    excerpt_pin = _digest(rendered)
    (archive_excerpts / excerpt_pin).write_bytes(rendered)
    (archive_excerpts / excerpt_pin).chmod(0o400)
    packet = dict(mission=mission, attempt=attempt, binding="binding",
                  payload={"public_request_channels": template["public_request_channels"]})
    cap = dict(requested_url=source, url=source, status=200, sha256=frozen_ref[1],
               bytes=indexes.stat().st_size, truncated=False, mime="application/json",
               presentation=renderer)
    attempt_root = Path(route["state"]) / _digest(_encode([mission, attempt]))
    cap["path"] = str(attempt_root / "captures" / cap["sha256"])
    cap["rendered_excerpt"] = dict(
        sha256=excerpt_pin, bytes=len(rendered),
        path=str(attempt_root / "excerpts" / excerpt_pin),
    )
    receipt = dict(identity(packet), hostname=route["hostname"], source_sha256=worker, mode="public_research",
                   status="completed", native_id="native-plan", final_response="{}",
                   captures=[cap], turns=[{"turn_id": "native-plan", "response": "{}"}])
    _write(window / "receipts" / (_digest(_encode(attempt)) + ".json"), receipt)
    captured = {key: cap[key] for key in ("requested_url", "url", "status", "sha256", "bytes", "truncated")}
    project = dict(child=child, investigation={"primary_record": identity_key},
                   ledger=dict(private_preflight="passed", package_sha256=[package]))
    round_record = dict(
        mission=mission, proposals=[project], ledger_facts={"mission": mission},
        planning_observations=dict(mission=mission, plan_attempt=attempt, native_turn="native-plan",
                                   receipt_sha256=submission_receipt_digest(receipt), captures=[captured]),
    )
    _write(window / "group-round-result.json", round_record)
    _write(window / "contract.json", contract)
    cold_rounds = [{"mission": mission, "sha256": _digest(_encode(round_record))}]
    if damage == "previous-round":
        older = dict(mission=original_mission, proposals=[dict(
            child="earlier-child", investigation={"primary_record": identity_key},
        )])
        _write(root_window / "group-round-result.json", older)
        _write(root_window / "contract.json", dict(contract, mission=original_mission))
        with closing(sqlite3.connect(root_window / "mission.sqlite")) as db:
            db.execute("CREATE TABLE prior(id INTEGER)")
        cold_rounds.insert(0, {"mission": original_mission, "sha256": _digest(_encode(older))})
    raw_primary = _encode({"body": "Original independently cited need"})
    primary_pin = _digest(raw_primary)
    ledger = window / "mission.sqlite"
    with closing(sqlite3.connect(ledger)) as db, db:
        db.executescript("""
            CREATE TABLE attempts(mission,id,binding,step,payload,payload_hash,native_id,state);
            CREATE TABLE bindings(id,node,agent,native_target);
            CREATE TABLE native_review_revisions(mission,revision,packet);
            CREATE TABLE native_review_sources(sha256,bytes);
        """)
        db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?)",
                   (mission, attempt, "binding", "plan", _encode(packet["payload"]), receipt["payload_hash"],
                    receipt["native_id"], "completed"))
        db.execute("INSERT INTO bindings VALUES (?,?,?,?)", ("binding", lead, lead, receipt["session_id"]))
        db.execute("INSERT INTO native_review_revisions VALUES (?,?,?)", (child, revision, _encode({
            "proposal": {"primary_request_url": primary}, "sources": [{"url": primary, "sha256": primary_pin}],
        })))
        db.execute("INSERT INTO native_review_sources VALUES (?,?)",
                   (primary_pin, b"changed source" if damage == "primary" else raw_primary))
    inventory = _write(path / "inventory.json", {
        p.relative_to(archived).as_posix(): _digest(p.read_bytes()) for p in root_window.rglob("*") if p.is_file()
    })
    proof = dict(child=child, revision=revision, developer="ubuntu", reviewer="mac", verified=True,
                 package_sha256=package, browser_receipt_sha256=browser)
    cold = _write(path / "cold.json", dict(
        mission=original_mission, group_trigger_sha256=_digest(b"start"), final_group_reply_sha256=_digest(b"reply"),
        authenticated_seed_count=1, final_group_reply_count=1, private_plan_admissions=1, operator_redrives=[],
        contract_sha256=_digest(_encode(dict(contract, mission=original_mission))), group_rounds={"results": cold_rounds},
        audited_round_summaries=[dict(mission=mission, ledger_facts_sha256=_digest(_encode(round_record["ledger_facts"])))],
        independently_audited_projects=[dict(mission=child, revision=revision, author="ubuntu", reviewer="mac",
                                            private_preflight=True)],
        cold_replay=dict(same_sql_dump=True, new_group_sends=0, new_private_dispatches=0,
                         new_native_or_provider_requests=0),
    ))
    original = dict(deployment=deployment, launch=launch, source_preflight=source_preflight, runtime=runtime,
                    template=template_ref, frozen_index=frozen_ref[0], frozen_get=frozen_get[0],
                    prior_primary=history, native_indexes=archive_sources, planner_excerpts=archive_excerpts,
                    release=dict(archive_root=archived, inventory_path=inventory[0], inventory_sha256=inventory[1],
                                 candidate_ledger=ledger.relative_to(archived).as_posix(), package_sha256=package))
    if damage == "native":
        indexes.write_bytes(b"changed native index")
    if damage == "frozen":
        frozen_ref[0].write_bytes(b"changed frozen index")
    if damage == "excerpt":
        (archive_excerpts / excerpt_pin).unlink()
    if label == "B":
        original["previous_window"] = _older_a(
            path, archived, cold, identity_key if damage == "previous-window" else "gh:other/repo:8",
        )
    return cold, original, proof, request


@pytest.mark.parametrize("damage, error", [
    (None, None), ("native", "differs from its seal"), ("projection", "original planner projection"),
    ("frozen", "differs from its seal"),
    ("previous", "previously proposed"), ("previous-round", "previously proposed"),
    ("primary", "original firsthand source"),
    ("excerpt", "missing sealed author rendered excerpt"),
    ("no_release", "did not independently verify the package"),
])
def test_source_credit_joins_original_planner_and_firsthand_bytes(tmp_path, monkeypatch, damage, error):
    adapter = _modules(monkeypatch)
    cold, originals, proof, request = _fixture(tmp_path, damage)

    def independently_review(**scope):
        assert scope["window_mission"] == "window-A"
        assert scope["authorized_routes"] == {}
        return dict(proof, verified=damage != "no_release")

    monkeypatch.setattr(adapter, "review_field_release", independently_review)
    if error:
        with pytest.raises(ValueError, match=error):
            adapter.audit_source_window(label="A", cold=cold, original=originals)
    else:
        audit = adapter.audit_source_window(label="A", cold=cold, original=originals)
        assert audit["credited_packages"] == [{
            "child": proof["child"], "package_sha256": proof["package_sha256"],
            "browser_receipt_sha256": proof["browser_receipt_sha256"], "request_sha256": request,
        }]
        (project,) = audit["rounds"][0]["projects"]
        assert project["in_precommit_and_native"] and project["in_this_planner_projection"]
        assert project["previously_proposed"] is False


@pytest.mark.parametrize("damage", [None, "previous-window"])
def test_b_source_credit_checks_demand_against_original_a(tmp_path, monkeypatch, damage):
    adapter = _modules(monkeypatch)
    cold, original, proof, request = _fixture(tmp_path, damage, label="B")
    monkeypatch.setattr(adapter, "review_field_release", lambda **_: proof)
    if damage:
        with pytest.raises(ValueError, match="previously proposed"):
            adapter.audit_source_window(label="B", cold=cold, original=original)
    else:
        result = adapter.audit_source_window(label="B", cold=cold, original=original)
        assert result["credited_packages"][0]["request_sha256"] == request
