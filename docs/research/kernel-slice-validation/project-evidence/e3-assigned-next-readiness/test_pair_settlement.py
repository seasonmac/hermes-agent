"""Pair settlement joins independently pinned synthetic input shapes."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest


def _pin(value):
    return sha256(value.encode()).hexdigest()


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _digest(value):
    return _pin(_json(value))


def _seal(path, name, body):
    file = path / (name + ".json")
    raw = _json(body)
    file.write_text(raw)
    file.chmod(0o600)
    return file, _pin(raw)


def _case(path, damage=None, *, worker_pins=None):
    def seal(name, body):
        return _seal(path, name, body)

    release = _pin("controller")
    worker, closed = worker_pins or (_pin("research"), _pin("closed"))
    goal = "【测试】Find and privately deliver an independently verified result."
    deployment = seal("deployment", {"controller_release": release,
                       "prospective_default_template_sha256": _pin("default"),
                       "baseline": {"controller_config_sha256": _pin("roster")},
                       "local_and_single_remote_public_worker": {
                           node: {"source_sha256": worker, "closed_worker_sha256_unchanged": closed}
                           for node in ("mac", "ubuntu")}})
    plan = {
        "controller_release": release, "assigned_worker_sha256": worker,
        "deployment_intent_sha256": deployment[1], "order": ["A", "B"],
        "maximum_starts": 2, "original_marked_goal": goal, "original_marked_goal_sha256": _pin(goal),
        "required_postterminal_observer_sha256": _pin(Path(__file__).with_name("field_review.py").read_text()),
        "required_excerpt_scorer_sha256": _pin(Path(__file__).with_name("field_score.py").read_text()),
        "windows": [],
    }
    source, windows, signed, release_args = {"windows": {}}, {}, {}, {}
    for index, label in enumerate(("A", "B")):
        mission, child = "window-" + label, "child-" + ("A" if damage == "child" else label)
        shared_id = "A" if damage in {"request", "package", "trigger", "reply"} and label == "B" else label
        if label == "A":
            primary_url, actual_request = "https://api.github.com/repos/example/tools/issues/21", "gh:example/tools:21"
        elif damage == "request":
            primary_url, actual_request = "https://github.com/Example/Tools/issues/21", "gh:example/tools:21"
        else:
            primary_url, actual_request = "https://softwarerecs.stackexchange.com/q/31/request", "se:softwarerecs:31"
        request = _pin("se:softwarerecs:32" if damage == "misattributed_request" and label == "B" else actual_request)
        package = _pin("package-" + (shared_id if damage == "package" else label))
        browser = _pin("browser-" + label)
        trigger = "trigger-" + (shared_id if damage == "trigger" else label)
        reply = "reply-" + (shared_id if damage == "reply" else label)
        members = [request, *[_pin(label + str(i)) for i in range(5)]]
        if request != _pin(actual_request):
            members[-1] = _pin(actual_request)
        source["windows"][label] = {"members_sha256": members, "body_sha256": _pin(label),
                                   "http_response_receipt_sha256": _pin("http-" + label),
                                   "first_page_count": 6, "candidate_worker_projected_members": 6}
        template = {"nodes": {node: {"sha256": worker} for node in ("mac", "ubuntu")},
                    "closed_nodes": {node: {"sha256": closed} for node in ("mac", "ubuntu")}}
        template_file = seal(label + "-template", template)
        plan["windows"].append({"label": label, "mission": mission, "template_sha256": template_file[1],
                                "membership_sha256": _digest(members), "members": 6, "exact_start_count": 1,
                                "exact_index_receipt_sha256": _pin("http-" + label), "index_body_sha256": _pin(label),
                                "require_terminal_window": "A" if label == "B" else None})
        contract = dict(template, mission=mission, goal=goal)
        completion = {"body": "Original group reply " + label, "evidence_sha256": _pin("result-" + label)}
        identity = {"mission": mission, "trigger_sha256": _digest(trigger), "reply_sha256": _digest(reply)}
        base_ms = 1_760_000_000_000
        created_ms = base_ms + (index * 100 if damage != "early_native_start" else index)
        native_trigger = "other-original" if damage == "native_trigger" and label == "B" else trigger
        native_packet = {"message_id": native_trigger, "chat_id": "test-chat", "receiving_app_id": "test-app"}
        callback = {"header": {"event_type": "im.message.receive_v1", "app_id": "test-app"},
                    "event": {"message": {"message_id": native_trigger, "chat_id": "test-chat",
                                          "create_time": str(created_ms)}}}
        callback_pin = _digest(callback)
        if damage == "native_callback" and label == "B":
            callback["event"]["message"]["create_time"] = str(created_ms + 1)
        gateway = {"observed": [{"ready": 1, "trigger": native_trigger,
                                  "packet": _json(native_packet), "envelope": _json(callback)}]}
        original = {"private_group_jobs": [{"mission": mission, "trigger": trigger, "reply_id": reply,
                                             "contract": _json(contract), "completion": _json(completion)}],
                    "feishu_projections": [{"mission": mission, "kind": "start", "platform_message": trigger,
                                             "received": trigger}],
                    "journal": [{"mission": mission, "seq": 100 * (1 - index if damage == "order" else index) + seq,
                                 "event": event, "recorded_at_ns": (base_ms + index * 100 + seq) * 1_000_000,
                                 "details": _json(details)} for seq, event, details in (
                                     (1, "private_work_queued", {"trigger": trigger, "contract_sha256": _digest(contract)}),
                                     (2, "private_work_returned", {"evidence_sha256": completion["evidence_sha256"]}),
                                     (3, "private_group_reply_delivered", {"trigger": trigger, "message_id": reply}),
                                 )]}
        cold = {"mission": mission, "group_trigger_sha256": _digest(trigger), "final_group_reply_sha256": _digest(reply),
                "native_callback_sha256": callback_pin,
                "authenticated_seed_count": 1, "final_group_reply_count": 1, "private_plan_admissions": 1,
                "operator_redrives": [], "contract_sha256": _digest(contract),
                "verified_group_result": completion["body"], "result_evidence_sha256": completion["evidence_sha256"],
                "independently_audited_projects": [{"mission": child, "author": "ubuntu", "reviewer": "mac",
                                                     "revision": "r-" + label, "private_preflight": True}],
                "cold_replay": {"same_sql_dump": True, "new_group_sends": 0,
                                "new_private_dispatches": 0, "new_native_or_provider_requests": 0}}
        body = _pin(completion["body"])
        mac = dict(identity, reply_body_sha256=body, native_parent_matches=True, exact_test_goal_verified=True,
                   exact_reply_body_verified=True, sender_ubuntu_app_verified=True, replying_mac_app_verified=True,
                   group_matches=True, authenticated_start_projection_count=1, original_reply_id_count=1,
                   operator_redrives=0)
        ubuntu = {"mission": mission, "body_hash": body, "native_parent_verified": True, "ubuntu_native_reads": 2,
                  "ubuntu_native_start_and_reply_verified": True, "ubuntu_gateway_start_ack": 1}
        credit = {"child": child, "request_sha256": request, "package_sha256": package, "browser_receipt_sha256": browser}
        audit = dict(identity, window=label, release=release, credited_packages=[credit], rounds=[
            {"projects": [{"child": child, "request_sha256": request, "identification": "primary_record",
                           "in_precommit_and_native": True, "in_this_planner_projection": True,
                           "previously_proposed": False, "package_sha256": [package]}]}])
        runtime = {"release": _pin("other") if damage == "controller" and label == "B" else release,
                   "controller_authenticated": True,
                   **{node: {"workers": [worker, closed], "feishu": "connected"} for node in ("mac", "ubuntu")}}
        windows[label] = {"template": template_file, **{
            key: seal(label + "-" + key, value) for key, value in (
                ("runtime", runtime), ("shared", original), ("gateway", gateway),
                ("cold", cold), ("mac", mac), ("ubuntu", ubuntu), ("audit", audit),
            )}}
        signed[label] = dict(credit, verified=True, developer="ubuntu", reviewer="mac", revision="r-" + label)
        archive_root = path / "private-runs"
        state = archive_root / mission
        state.mkdir(parents=True)
        ledger = state / "mission.sqlite"
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("CREATE TABLE native_review_revisions (mission TEXT, revision TEXT, packet TEXT)")
            db.execute("INSERT INTO native_review_revisions VALUES (?,?,?)",
                       (child, "r-" + label, _json({"proposal": {"primary_request_url": primary_url}})))
        ledger_name = ledger.relative_to(archive_root).as_posix()
        inventory_path, inventory_sha256 = seal(label + "-inventory", {ledger_name: sha256(ledger.read_bytes()).hexdigest()})
        release_args[label] = {"candidate_ledger": ledger_name, "package_sha256": package,
                               "archive_root": archive_root, "inventory_path": inventory_path,
                               "inventory_sha256": inventory_sha256}
    qualified = seal("source", source)
    plan["source_preflight_outcome_sha256"] = qualified[1]
    if damage == "launch":
        plan["deployment_intent_sha256"] = _pin("different deployment")
    if damage == "observer_pin":
        plan["required_postterminal_observer_sha256"] = _pin("different observer")
    if damage == "scorer_pin":
        plan["required_excerpt_scorer_sha256"] = _pin("different scorer")
    launch = seal("launch", plan)
    if damage == "missing":
        del windows["B"]["ubuntu"]
    if damage == "changed_anchor":
        file, _ = windows["B"]["ubuntu"]
        file.write_text(file.read_text() + " ")
    return {"deployment": deployment, "launch": launch, "source_preflight": qualified,
            "windows": windows, "release_evidence": release_args}, signed


def _resident_case(path, damage):
    path = path.resolve()
    path.chmod(0o700)

    def seal(name, body):
        return _seal(path, name, body)

    source = Path(__file__).resolve().parents[2] / "reproducibility/releases/e0a0ed92/source-lock.json"
    source_lock = (source, sha256(source.read_bytes()).hexdigest())
    build = json.loads(source.read_bytes())
    files = {item["package_path"]: item["sha256"] for item in build["files"].values()}
    args, signed = _case(path, worker_pins=(files["native_mission_worker.py"], files["native_generation_worker.py"]))
    launch = json.loads(args["launch"][0].read_bytes())
    deployment = json.loads(args["deployment"][0].read_bytes())
    original, target = launch["controller_release"], build["release_tree_sha256"]
    roster = deployment["baseline"]["controller_config_sha256"]
    default = deployment["prospective_default_template_sha256"]
    rows = []
    for window in launch["windows"]:
        scope = {key: window[key] for key in ("mission", "template_sha256", "require_terminal_window")}
        scope["id"] = window["label"]
        rows.append(dict(scope, approval_scope_sha256=_digest(dict(
            scope, deployment_intent_sha256=args["deployment"][1], launch_intent_sha256=args["launch"][1],
            original_marked_goal_sha256=launch["original_marked_goal_sha256"],
        ))))
    if damage == "scope":
        rows[1]["mission"] = "other-window"
    workers = [files["native_mission_worker.py"], files["native_generation_worker.py"]]
    plan = seal("prepared-plan", dict(
        release=original, windows=rows, default_template_sha256=default, controller_roster_sha256=roster,
        goal_sha256=launch["original_marked_goal_sha256"], workers=dict(mac=workers, ubuntu=workers),
        models={node: dict(provider=node, model="field-model") for node in ("mac", "ubuntu")},
    ))
    scope = seal("cutover-field-scope", dict(
        schema="hermes-e3-rollback-field-scope-v1", field_plan_sha256=plan[1],
        windows={row["id"]: row["mission"] for row in rows},
    ))
    sender = _pin("sender-deployment")
    window_policy = {row["id"]: {
        key: row[key] for key in ("mission", "template_sha256", "approval_scope_sha256")
    } | {"goal_sha256": launch["original_marked_goal_sha256"]} for row in rows}
    policy = seal("candidate-policy", {"resident_witness_v1": True, "template": "/retained/template.json",
                                      "field_admission_v1": {
        "field_plan_sha256": plan[1], "sender_deployment_sha256": sender, "windows": window_policy}})
    store = {"path": "/retained/mission.sqlite", "device": 1, "inode": 2}
    package = f"/retained/{target}"
    resident = dict(release=target, package=package, database=store["path"], database_device=store["device"],
                    database_inode=store["inode"], owner_instance_sha256=_pin("owner"),
                    service_sha256=files["private_feishu_service.py"], admission_sha256=files["private_field_admission.py"],
                    policy_sha256=_digest(json.loads(policy[0].read_bytes())))
    if damage == "build":
        resident["service_sha256"] = _pin("unapproved-service")
    transition = seal("resident-transition", dict(
        schema="hermes-e3-resident-transition-v1", authorized=damage != "authorization",
        original_plan_sha256=plan[1], original_release=original, resident_controller=resident,
        sender_deployment_sha256=sender, approval_scope_sha256={r["id"]: r["approval_scope_sha256"] for r in rows},
    ))
    cutover = seal("cutover-plan", dict(
        schema="hermes-e3-resident-cutover-v1", store=store, legacy_identity=None, config=["/retained/config.json", roster],
        field_scope=[str(scope[0]), scope[1]],
        targets={"predecessor": {"release": _pin("predecessor")}, "candidate": {
            "release": target, "policy": [str(policy[0]), policy[1]], "template": ["/retained/template.json", default],
        }},
        publication={"controller": {"destination": package, "sha256": target}},
        sources={"original_field": [str(plan[0]), plan[1]], "candidate_source": [str(source), source_lock[1]],
                 "sender_deployment": ["/retained/sender.json", sender]},
    ))
    approval = seal("cutover-approval", dict(
        approved=True, operation="switch_e3_resident_controller", plan_sha256=cutover[1],
    ))
    before_file, final_file = path / "before.sqlite", path / "final.sqlite"
    with closing(sqlite3.connect(before_file)) as db, db:
        db.execute("CREATE TABLE retained (id INTEGER PRIMARY KEY)")
    final_file.write_bytes(before_file.read_bytes())
    before = (before_file, sha256(before_file.read_bytes()).hexdigest())
    final = (final_file, sha256(final_file.read_bytes()).hexdigest())
    started_at = 1_760_000_001_000_000_000 if damage == "late-switch" else 1_759_999_999_999_000_000
    receipt = dict(plan_sha256=cutover[1], approval_sha256=approval[1], before_file=before_file.name,
                   before_sha256=before[1], before_observed_at_ns=started_at)
    settled = seal("cutover-settled", dict(
        receipt, state="rolled_back" if damage == "rollback" else "activated",
        history="unchanged", final_file=final_file.name, final_sha256=final[1], legacy_receipt_sha256=None,
    ))
    for label, refs in args["windows"].items():
        health = json.loads(refs["runtime"][0].read_bytes())
        instance = dict(resident)
        if damage == "instance" and label == "B":
            instance["owner_instance_sha256"] = _pin("new-process")
        health.update(release=target, controller_roster_sha256=roster, default_template_sha256=default,
                      policy_sha256=policy[1], resident_controller=instance, database_identity=store)
        for node in ("mac", "ubuntu"):
            health[node].update(provider=node, model="field-model")
        refs["runtime"] = seal(f"{label}-resident-runtime", health)
        audit = json.loads(refs["audit"][0].read_bytes())
        audit["release"] = original if damage == "stale-audit" and label == "B" else target
        refs["audit"] = seal(f"{label}-resident-audit", audit)
    args["resident_evidence"] = dict(
        prepared_plan=plan, transition=transition, cutover_plan=cutover, cutover_approval=approval, field_scope=scope,
        candidate_policy=policy, source_lock=source_lock, started=seal("cutover-started", receipt),
        candidate_started=seal("cutover-candidate-started", receipt), settled=settled, before=before, final=final,
    )
    if damage == "snapshot":
        final_file.write_bytes(b"changed")
    if damage == "no-transition":
        del args["resident_evidence"]
    return args, signed


def _bound_scorer(monkeypatch, signed, *, unverified=False):
    fixture = Path(__file__).resolve()
    monkeypatch.syspath_prepend(str(fixture.parents[2] / "integration"))
    monkeypatch.syspath_prepend(str(fixture.parents[6] / "collaboration-runtime" / "src"))
    import pair_settlement

    def verify_release(*, candidate_ledger, authorized_routes, window_mission, package_sha256, **_):
        assert authorized_routes == {}
        assert window_mission == Path(candidate_ledger).parent.name
        evidence = signed[window_mission[-1]].copy()
        assert evidence["package_sha256"] == package_sha256
        if unverified:
            evidence["verified"] = False
        return evidence

    monkeypatch.setattr(pair_settlement, "review_field_release", verify_release)
    return pair_settlement.settle_pair


@pytest.mark.parametrize("damage", [None, "request", "child", "package", "trigger", "reply",
                                   "controller", "launch", "order", "missing", "changed_anchor", "self_asserted",
                                   "misattributed_request", "observer_pin", "scorer_pin", "early_native_start",
                                   "native_callback", "native_trigger"])
def test_pair_requires_two_distinct_independently_verified_releases(tmp_path, monkeypatch, damage):
    args, signed = _case(tmp_path, damage)
    settle_pair = _bound_scorer(monkeypatch, signed, unverified=damage == "self_asserted")
    if damage is not None:
        with pytest.raises(ValueError):
            settle_pair(**args)
    else:
        settlement = settle_pair(**args)
        assert settlement["qualifying_deliveries"] == 2
        assert set(settlement["windows"]) == {"A", "B"}


@pytest.mark.parametrize("damage, expected_error", [
    (None, None),
    ("no-transition", "observed controller"),
    ("authorization", "transition approval differs"),
    ("rollback", "did not settle as an activated"),
    ("scope", "changes the original A/B scope"),
    ("instance", "window readback differs"),
    ("build", "does not reproduce the approved admission code"),
    ("snapshot", "differs from its seal"),
    ("stale-audit", "source audit belongs to a different launch"),
    ("late-switch", "queued before the approved resident cutover"),
])
def test_pair_uses_only_the_approved_activated_resident_release(tmp_path, monkeypatch, damage, expected_error):
    args, signed = _resident_case(tmp_path, damage)
    settle_pair = _bound_scorer(monkeypatch, signed)
    if damage is not None:
        with pytest.raises(ValueError, match=expected_error):
            settle_pair(**args)
        return

    settlement = settle_pair(**args)
    assert settlement["qualifying_deliveries"] == 2
    assert settlement["controller_release"].startswith("e0a0ed92")
    assert settlement["launch_sha256"] == args["launch"][1]
    assert settlement["resident_transition_sha256"] == args["resident_evidence"]["transition"][1]
    assert settlement["cutover_settlement_sha256"] == args["resident_evidence"]["settled"][1]
