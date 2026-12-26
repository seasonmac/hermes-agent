"""Run a private two-Hermes mission from an authenticated Feishu group start."""

import argparse
import copy
from contextlib import closing
import fcntl
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from uuid import NAMESPACE_URL, uuid5

from collab_runtime.feishu_bridge import Bridge, server
import private_field_admission
import private_human_grant
from collab_runtime.store import Rejected, canonical, digest, one, record

LOG = logging.getLogger(__name__)


def private_json_bytes(path):
    path = Path(path)
    if path.stat().st_mode & 0o077:
        raise ValueError(f"expected owner-only configuration: {path.name}")
    return path.read_bytes()


def private_json(path):
    return json.loads(private_json_bytes(path))


def lead_receipt(state, config, kernel, turn):
    from private_mission import packet_of
    from private_mission_transport import validate_receipt

    lead = config.get("lead", "mac")
    receipt = json.loads(
        (state / "receipts" / (digest(turn["id"]) + ".json")).read_bytes()
    )
    route = config["nodes"][lead]
    if not (turn["step"] == "plan" and config.get("planner_research")):
        route = {**route, **config.get("closed_nodes", {}).get(lead, {})}
    validate_receipt(route, packet_of(kernel.attempt(turn["id"])), receipt)
    if (
        receipt["status"],
        receipt["native_id"],
        receipt["session_id"],
        receipt["hostname"],
    ) != ("completed", turn["native_id"], turn["native_target"], turn["authority"]):
        raise ValueError("private result differs from original lead turn")
    return receipt


def budget_receipt(state, config, observation):
    from collab_runtime.kernel import Kernel
    from private_attempt_budget import exhausted

    kernel = Kernel(state / "mission.sqlite")
    mid, lead = config["mission"], config.get("lead", "mac")
    with kernel.store.transaction(write=False) as db:
        fact = {"reason": "budget_exhausted", "attempt_budget": exhausted(db, mid)}
        stored = one(
            db,
            "SELECT details FROM journal WHERE mission=? AND event='parent_budget_exhausted'",
            (mid,),
        )
        if observation["parent_exit"] != fact or json.loads(stored[0])[
            "result_sha256"
        ] != digest(fact):
            raise ValueError("unbound private budget exit")
        turn = one(
            db,
            """SELECT a.id,a.step,a.native_id,b.authority,b.native_target FROM attempts a
            JOIN bindings b ON b.id=a.binding WHERE a.mission=? AND b.agent=? AND a.state='completed'
            ORDER BY a.rowid DESC LIMIT 1""",
            (mid, lead),
        )
        starts = db.execute(
            """SELECT count(*) FROM native_development_attempts WHERE mission IN
            (SELECT child FROM private_child_assignments WHERE parent=?)""",
            (mid,),
        ).fetchone()[0]
    receipt = lead_receipt(state, config, kernel, turn)
    return dict(
        body=f"Mission {mid}：原任务已用完 {fact['attempt_budget']['slots']} 个原生回合额度。"
        f"研发已启动 {starts} 次，预算退出已留档。",
        native_session_id=receipt["session_id"],
        native_turn_id=receipt["native_id"],
        evidence_sha256=digest(fact),
    )


def project_status(audited, outcome, *, evidence_handoff=False, citation_handoff=False):
    if (
        outcome["mission"] != audited["child"]
        or digest(outcome) != audited["result_sha256"]
    ):
        raise ValueError("private project result differs from the audited child")
    verdict = audited.get("verdict")
    facts = ["独立研发准入 " + verdict] if verdict in ("PASS", "HOLD") else []
    raw = outcome.get("raw_review") or {}
    original_vote = (raw.get("vote") or raw).get("verdict")
    if not facts and original_vote in ("PASS", "HOLD"):
        facts.append("审核者原生意见 " + original_vote)
    blocked = {
        "development_failed": "开发失败，未进入浏览器 QA",
        "development_resubmission_declined": "原作者在重交回合选择停止，未进入浏览器 QA",
        "development_cancelled": "开发已取消，未进入浏览器 QA",
        "budget_exhausted": "回合额度已用尽",
        "unverified_development_conditions": "冻结的研发条件尚未核验完整，研发未启动",
        "unverified_new_opportunity": "新机会或新增证据未获核验，研发未启动",
        "browser_smoke_failed": "开发者浏览器检查未通过",
        "invalid_independent_browser_plan": "独立浏览器 QA 计划无效",
        "independent_browser_failed": "独立浏览器 QA 未通过",
        "independent_browser_hold": "独立浏览器 QA 暂缓",
    }
    from private_group_stop_reason import describe
    finding = (describe(outcome, citation_handoff=citation_handoff)
               if evidence_handoff or outcome.get("release_blocked") == "independent_review_unavailable" else None)
    if finding and not outcome.get("development_starts"):
        facts.extend([finding, "研发未启动"])
    elif audited.get("release_pass"):
        facts.append("私有发布前验收通过")
    elif outcome.get("release_blocked"):
        facts.append(blocked.get(outcome["release_blocked"], "私有预检受阻"))
    elif verdict == "HOLD":
        facts.append("研发未启动")
    elif outcome.get("archive_reason"):
        facts.append("调查者停止提案")
    elif outcome.get("release_acceptance", {}).get("verdict") == "HOLD":
        facts.append("私有发布前验收 HOLD")
    else:
        facts.append("私有预检尚未通过")
    return "，".join(facts)


_PLANNING_FAILURES = {
    "plan_owner_revision_invalid": {
        "owner_missing": "更正后仍未填写负责人",
        "wrong_peer": "更正后的负责人仍不是指定同伴",
        "assignment_count_changed": "更正后的调查任务数量不符合原来的一项分派",
        "objective_changed": "更正时改动了原调查目标",
        "invalid_plan": "更正后的规划说明或停止标记不符合原分派要求",
    },
    "plan_owner_revision_failed": {
        "native_format_failure": "更正回合的输出格式不符合约定",
        "native_output_limit": "更正回合达到模型输出上限，未生成完整方案",
        "native_failure": "更正回合已确认执行失败，未得到可用方案",
    },
    "plan_owner_revision_budget_exhausted": {
        "no_remaining_slot": "原生回合额度已用尽，无法启动更正",
    },
}


def planning_failure_result(state, config, reason):
    from private_group_reference import source_db
    from private_plan_owner_repair import audited_failure

    with closing(source_db(state)) as db:
        db.execute("BEGIN")
        fact = audited_failure(db, state, config)
        if not fact or fact["reason"] != reason or reason not in _PLANNING_FAILURES:
            raise ValueError("planning failure differs from the settled native evidence")
        attempt = fact.get("revision_attempt", fact["original_attempt"])
        turn = one(db, """SELECT a.native_id,b.native_target FROM attempts a JOIN bindings b
                       ON b.id=a.binding WHERE a.id=? AND a.mission=? AND b.agent=?""",
                   (attempt, config["mission"], config["lead"]))
        assigned = db.execute("SELECT 1 FROM private_child_assignments WHERE parent=?",
                              (config["mission"],)).fetchone()
        if assigned:
            raise ValueError("terminal planner failure conflicts with assigned work")
    return dict(
        body=f"Mission {config['mission']}：规划中止。原方案缺少调查负责人，"
             f"{_PLANNING_FAILURES[reason][fact['detail']]}。本轮研发未启动。",
        native_session_id=turn["native_target"], native_turn_id=turn["native_id"],
        planner_failure=fact, evidence_sha256=digest(fact),
    )


def run_private(state, config):
    if "group_opportunity_rounds_v1" in config:
        from private_group_rounds import drive

        return drive(state, config, run_one_private_round)
    return run_one_private_round(state, config)


def run_one_private_round(state, config):
    from collab_runtime.kernel import Kernel
    from private_group_selector import attach
    from private_mission import run_contract
    from private_mission_portfolio import audit
    from private_stop_challenge import adjudicate

    try:
        observation = run_contract(state, config)
    except Rejected as error:
        if config.get("group_plan_owner_repair_v1") is not True or error.code not in _PLANNING_FAILURES:
            raise
        return planning_failure_result(state, config, error.code)
    if "repeat_planning_stop" in observation:
        from private_repeat_replan import stop_result
        return stop_result(state, config)
    if "parent_exit" in observation:
        return attach(state, config, budget_receipt(state, config, observation))
    evidence = audit(state)
    if not evidence or evidence["mission"] != config["mission"]:
        raise ValueError("private observation lacks a settled parent conclusion")
    summary_failure = evidence.get("summary_failure")
    if summary_failure != observation.get("summary_failure"):
        raise ValueError("private observation differs from the failed original summary")
    if summary_failure:
        from private_empty_summary import group_result
        return attach(state, config, group_result(config, evidence), technical_exit=True)
    failure = evidence.get("review_failure")
    if failure != observation.get("review_failure"):
        raise ValueError("private observation differs from the independent review failure")
    if failure:
        lead_attempt = observation["plan_attempt"]
    else:
        summary = observation["parent_summary"]
        if evidence["summary_turn"] != summary["native_id"]:
            raise ValueError("private observation differs from original lead summary")
        lead_attempt = summary["attempt"]
    kernel = Kernel(state / "mission.sqlite")
    with kernel.store.transaction(write=False) as db:
        turn = one(
            db,
            """SELECT a.id,a.step,a.native_id,b.authority,b.native_target FROM attempts a
            JOIN bindings b ON b.id=a.binding WHERE a.id=? AND a.mission=?
            AND a.state='completed' AND b.agent=?""",
            (lead_attempt, config["mission"], config.get("lead", "mac")),
        )
    receipt = lead_receipt(state, config, kernel, turn)
    projects = evidence["children"]
    starts = sum(child["starts"] for child in projects)
    ready = sum(bool(child["release_pass"]) for child in projects)
    peer = observation.get("stop_challenge")
    outcomes = {item["mission"]: item for item in observation["projects"]}
    if set(outcomes) != {item["child"] for item in projects}:
        raise ValueError("private group result is missing an audited project")
    evidence_handoff = config.get("group_evidence_handoff_v1") is True
    evidence_flags = dict(evidence_handoff=evidence_handoff,
                          citation_handoff=config.get("group_citation_handoff_v1") is True)
    status = (
        "。".join(
            f"候选 {i}，" + project_status(child, outcomes[child["child"]], **evidence_flags)
            for i, child in enumerate(projects, 1)
        )
        or "规划者已停止调查"
    )
    if peer:
        source = state.with_name(state.name + ".stop-review")
        result = json.loads((source / "challenge-result.json").read_bytes())
        outcome = adjudicate(
            source, json.loads((source / "contract.json").read_bytes()), result
        )
        if peer["status"] != outcome or peer["result_sha256"] != digest(result):
            raise ValueError("private peer outcome differs from its native ledger")
        if outcome == "independent_review_unavailable":
            failure = dict(mission=result["mission"], **result["review_failure"])
        starts += result["development_starts"]
        ready += outcome == "accepted_private_package"
        status = {
            "independent_challenger_upheld_stop": "同伴独立复核后维持停止",
            "independent_review_held": "独立评审暂缓研发",
            "independent_review_unavailable": "同伴提案的独立评审中止",
            "accepted_private_package": "独立复核产生通过私有预检的包",
            "unverified_development_conditions": "冻结的研发条件尚未核验完整",
            "private_file_cases_unverified": "同伴提案的独立文件验收受阻",
            "unverified_new_opportunity": "新机会或新增证据尚未核验",
            **({"unverified_proposer_sources": "同伴补查的原始证据未通过核验"} if evidence_handoff else {}),
            "stop_review_budget_exhausted": "独立复核额度已用尽",
            "independent_worker_failed_without_opinion": "同伴执行失败，未得到独立意见",
            "private_release_not_accepted": "私有发布前验收未通过",
        }.get(outcome, outcome)
        if result.get("decision") or result.get("release_blocked") or (evidence_handoff and result.get("archive_reason")):
            scoped = {
                "child": result["mission"],
                "result_sha256": digest(result),
                "verdict": result.get("decision", {}).get("verdict"),
                "release_pass": outcome == "accepted_private_package",
            }
            status += "，" + project_status(scoped, result, **evidence_flags)
    if config.get("group_development_recovery_v1"):
        from private_group_build_recovery import earlier_resumes
        resumed = earlier_resumes([state, source] if peer else [state])
        if resumed:
            status += "。已独立复审原研发版本 " + "、".join(r[:12] for r in resumed)
    # The authorized group gets the adjudicated result; sources, prompts and artifacts stay private.
    return attach(state, config, dict(
        body=f"Mission {config['mission']}：{status}。研发启动 {starts} 次，私有预检通过 {ready} 个。",
        native_session_id=receipt["session_id"],
        native_turn_id=receipt["native_id"],
        evidence_sha256=digest(dict(parent=evidence, stop_review=peer)),
        **({"review_failure": failure} if failure else {}),
    ))


class PrivateBridge(Bridge):
    def __init__(self, config, private):
        super().__init__(config)
        self.private = private
        self.prefix = private["mission_prefix"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,100}", self.prefix):
            raise ValueError("expected explicit private mission prefix")
        template_bytes = private_json_bytes(private["template"])
        self.template = json.loads(template_bytes)
        self.template_sha256 = sha256(template_bytes).hexdigest()
        from private_empty_summary import enabled as summary_settlement_enabled
        summary_settlement_enabled(self.template)
        from private_group_selector import enabled as selector_enabled
        selector_enabled(self.template)
        if "group_repeat_replan_v1" in self.template:
            from private_repeat_replan import enabled as repeat_replan_enabled
            repeat_replan_enabled(self.template)
        if "group_opportunity_rounds_v1" in self.template:
            from private_group_rounds import limit

            limit(self.template)
        if self.template.get("lead", "mac") != self.lead:
            raise ValueError("private lead must be the Feishu lead")
        self.root = Path(private["state_root"])
        if not self.root.is_absolute():
            raise ValueError("expected absolute private state root")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.previous_history = None
        self.field_windows = private_field_admission.policy(private)
        self.wake = threading.Event()
        with self.kernel.store.transaction() as db:
            private_human_grant.initialize(db)
            db.execute("""CREATE TABLE IF NOT EXISTS private_group_jobs (
                mission TEXT PRIMARY KEY REFERENCES missions(id), attempt TEXT UNIQUE NOT NULL REFERENCES attempts(id),
                trigger TEXT UNIQUE NOT NULL, contract TEXT NOT NULL, completion TEXT, reply_id TEXT, first_send REAL,
                failures INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0, last_error TEXT)""")
            db.execute(
                "CREATE TABLE IF NOT EXISTS private_group_storage (mission TEXT PRIMARY KEY REFERENCES private_group_jobs(mission), directory TEXT NOT NULL)"
            )
            if self.field_windows:
                private_field_admission.initialize(db)

        from private_group_build_recovery import enabled as recovery_enabled
        recovery = recovery_enabled(self.template)
        if "previous_group_ref" in self.template:
            from private_group_reference import resolve
            with self.kernel.store.transaction(write=False) as db:
                self.previous_history = resolve(db, self.template["previous_group_ref"], compare_records=self.template.get("public_record_identity_v1") is True, recover_build=recovery, ledger_summary=self.template.get("group_ledger_summary_v1") is True)

    def group_template(self):
        template = dict(self.template)
        if self.previous_history is not None:
            template["group_opportunity_history_v1"] = self.previous_history
        return template

    def _authorize_human_start(self, db, node, data, mission, goal):
        grant = private_human_grant.lookup(db, mission)
        if grant is not None:
            return private_human_grant.permits(grant, node, data, goal)
        return super()._authorize_human_start(db, node, data, mission, goal)

    def prepare_start(self, mission, goal, **contract):
        with self.kernel.store.transaction(write=False) as db:
            if private_field_admission.reserved(self, db, mission):
                raise Rejected("field_start_requires_original_approval")
        return super().prepare_start(mission, goal, **contract)

    def inbound(self, node, data):
        # Claim the original native input and queue its private work in the same SQLite transaction.
        with self.kernel.store.transaction() as db:
            field = private_field_admission.incoming(self, db, data)
            scoped = copy.copy(self)
            scoped.kernel = self._transaction_kernel(db)
            previous = db.execute(
                "SELECT 1 FROM feishu_inputs WHERE node=? AND message_id=?",
                (node, data.get("message_id")),
            ).fetchone()
            decision = Bridge.inbound(scoped, node, data)
            if decision["action"] != "turn" or decision["kind"] != "plan":
                return decision
            mid = decision["mission_id"]
            grant = private_human_grant.lookup(db, mid)
            if grant is None and field is None and not mid.startswith(self.prefix):
                return decision
            if (
                previous
                and not db.execute(
                    "SELECT 1 FROM private_group_jobs WHERE mission=?", (mid,)
                ).fetchone()
            ):
                return decision
            if grant is not None and data.get("sender_type") != "user":
                raise Rejected("human_goal_grant_requires_user")
            if field is not None:
                if field["mission"] != mid or grant is not None:
                    raise Rejected("field_original_mismatch")
                template = json.loads(field["template"])
            else:
                template = json.loads(grant["template"]) if grant is not None else self.group_template()
            contract = dict(template, mission=mid, goal=decision["body"])
            if contract.get("group_demand_alignment_v1") is True and not previous:
                from private_prior_demand import freeze
                contract = freeze(db, contract, decision["attempt_id"])
            inserted = db.execute(
                """INSERT OR IGNORE INTO private_group_jobs(mission,attempt,trigger,contract)
                VALUES(?,?,?,?)""",
                (mid, decision["attempt_id"], data["message_id"], canonical(contract)),
            ).rowcount
            if inserted:
                if field is not None:
                    private_field_admission.hold(db, field, mid, decision["attempt_id"], data["message_id"])
                if grant is not None:
                    private_human_grant.consume(db, grant, mid, decision["attempt_id"], data)
                if mid.endswith(".stop-review"):
                    raise Rejected("reserved_private_state_name")
                directory = self.root / mid
                if directory.exists():
                    raise Rejected("private_state_directory_already_exists")
                db.execute(
                    "INSERT INTO private_group_storage VALUES(?,?)",
                    (mid, str(directory)),
                )
                record(
                    db,
                    mid,
                    "private_work_queued",
                    decision["attempt_id"],
                    trigger=data["message_id"],
                    contract_sha256=digest(contract),
                )
        self.wake.set()
        return {"action": "private_queued", "mission_id": mid}

    def result(self, node, data):
        with self.kernel.store.transaction(write=False) as db:
            if db.execute(
                "SELECT 1 FROM private_group_jobs WHERE attempt=?",
                (data.get("attempt_id"),),
            ).fetchone():
                raise Rejected("private_native_result_required")
        return super().result(node, data)

    def process(self, mid, run, reply):
        with self.kernel.store.transaction(write=False) as db:
            if not private_field_admission.can_dispatch(db, mid):
                return
            state = Path(
                one(
                    db,
                    "SELECT directory FROM private_group_storage WHERE mission=?",
                    (mid,),
                )[0]
            )
        state.mkdir(exist_ok=True, mode=0o700)
        with (state / "feishu-dispatch.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.kernel.store.transaction(write=False) as db:
                job = dict(
                    one(db, "SELECT * FROM private_group_jobs WHERE mission=?", (mid,))
                )
                has_field_gate = private_field_admission.has_dispatch_gate(db, mid)
            if job["reply_id"]:
                return
            if job["completion"]:
                completed = json.loads(job["completion"])
            else:
                if has_field_gate and not private_field_admission.claim_dispatch(self.kernel, job):
                    return
                completed = run(state, json.loads(job["contract"]))
                with self.kernel.store.transaction() as db:
                    scoped = copy.copy(self)
                    scoped.kernel = self._transaction_kernel(db)
                    Bridge.result(
                        scoped,
                        self.lead,
                        dict(
                            kind="failed" if any(key in completed for key in ("planner_failure", "review_failure", "summary_failure")) else "complete",
                            attempt_id=job["attempt"],
                            trigger_message_id=job["trigger"],
                            chat_id=self.nodes[self.lead]["chat_id"],
                            **{
                                k: completed[k]
                                for k in ("body", "native_session_id", "native_turn_id")
                            },
                        ),
                    )
                    db.execute(
                        "UPDATE private_group_jobs SET completion=? WHERE mission=?",
                        (canonical(completed), mid),
                    )
                    record(
                        db,
                        mid,
                        "private_work_returned",
                        job["attempt"],
                        evidence_sha256=completed["evidence_sha256"],
                    )
            with self.kernel.store.transaction() as db:
                db.execute(
                    "UPDATE private_group_jobs SET first_send=COALESCE(first_send,?) WHERE mission=?",
                    (time.time(), mid),
                )
                first = one(
                    db,
                    "SELECT first_send FROM private_group_jobs WHERE mission=?",
                    (mid,),
                )[0]
            if time.time() - first > 50 * 60:
                raise ValueError(
                    "native reply outside the UUID retry window requires reconciliation"
                )
            delivery = dict(
                trigger=job["trigger"],
                text=completed["body"],
                uuid=str(
                    uuid5(NAMESPACE_URL, "private-feishu-result/" + job["attempt"])
                ),
            )
            sent = reply(delivery)
            if not isinstance(sent, str) or not re.fullmatch(r"om_[a-zA-Z0-9]+", sent):
                raise ValueError("missing private Feishu reply receipt")
            with self.kernel.store.transaction() as db:
                db.execute(
                    "UPDATE private_group_jobs SET reply_id=?,last_error=NULL WHERE mission=?",
                    (sent, mid),
                )
                record(
                    db,
                    mid,
                    "private_group_reply_delivered",
                    job["attempt"],
                    message_id=sent,
                    trigger=job["trigger"],
                )

    def serve_jobs(self, reply):
        from private_mission_transport import NativeTurnFailed

        while True:
            self.wake.clear()
            with self.kernel.store.transaction(write=False) as db:
                pending = private_field_admission.due_jobs(db, time.time())
            for row in pending:
                try:
                    self.process(row["mission"], run_private, reply)
                except Exception as error:
                    LOG.exception("private mission %s needs recovery", row["mission"])
                    with self.kernel.store.transaction() as db:
                        permanent = isinstance(error, (Rejected, ValueError)) or (
                            isinstance(error, NativeTurnFailed)
                            and bool(error.native_id)
                        )
                        job = one(
                            db,
                            "SELECT failures FROM private_group_jobs WHERE mission=?",
                            (row["mission"],),
                        )
                        redriven = db.execute(
                            "SELECT 1 FROM journal WHERE mission=? AND event='private_operator_redrive'",
                            (row["mission"],),
                        ).fetchone()
                        blocked = permanent or job["failures"] >= 5 or bool(redriven)
                        db.execute(
                            """UPDATE private_group_jobs SET failures=failures+1, last_error=?,
                            retry_at=CASE WHEN ? THEN -1 ELSE ?+min(300, 5*(1 << min(failures,6))) END
                            WHERE mission=?""",
                            (
                                type(error).__name__,
                                blocked,
                                time.time(),
                                row["mission"],
                            ),
                        )
                        if blocked:
                            record(
                                db,
                                row["mission"],
                                "private_work_blocked",
                                row["mission"],
                                reason=getattr(error, "code", type(error).__name__),
                            )
            self.wake.wait(3)


def feishu_reply(settings, account):
    from dotenv import dotenv_values
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

    creds = dotenv_values(settings["feishu_env"], interpolate=False)
    if creds.get("FEISHU_APP_ID") != account["app_id"] or not creds.get(
        "FEISHU_APP_SECRET"
    ):
        raise ValueError("private reply account differs from the receiving gateway")
    client = (
        lark.Client.builder()
        .app_id(account["app_id"])
        .app_secret(creds["FEISHU_APP_SECRET"])
        .build()
    )

    def reply(data):
        body = (
            ReplyMessageRequestBody.builder()
            .msg_type("text")
            .content(canonical({"text": data["text"]}))
            .uuid(data["uuid"])
            .build()
        )
        request = (
            ReplyMessageRequest.builder()
            .message_id(data["trigger"])
            .request_body(body)
            .build()
        )
        result = client.im.v1.message.reply(request)
        if not result.success():
            raise RuntimeError(f"Feishu reply returned code {result.code}")
        return result.data.message_id

    return reply


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--private-config", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve")
    grant = commands.add_parser("issue-goal")
    grant.add_argument("--goal", required=True)
    grant.add_argument("--ttl-seconds", type=int, default=3600)
    check = commands.add_parser("inspect-block")
    check.add_argument("--mission", required=True)
    recover = commands.add_parser("resume-blocked")
    for key in ("mission", "expected-error", "contract-sha256", "failure-sha256"):
        recover.add_argument("--" + key, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    config_bytes = private_json_bytes(args.config)
    config = json.loads(config_bytes)
    private = private_json(args.private_config)
    if args.command == "inspect-block":
        from private_group_recovery import inspect_file

        print(canonical(inspect_file(config["database"], args.mission)))
        return
    bridge = PrivateBridge(config, private)
    if args.command == "issue-goal":
        print(canonical(private_human_grant.issue(bridge, args.goal, args.ttl_seconds)))
        return
    if args.command == "resume-blocked":
        from private_group_recovery import resume

        print(
            canonical(
                resume(
                    bridge,
                    args.mission,
                    args.expected_error,
                    args.contract_sha256,
                    args.failure_sha256,
                )
            )
        )
        return
    reply = feishu_reply(private, bridge.nodes[bridge.lead])
    with server(bridge, config["port"]) as http:
        if "resident_witness_v1" in private:
            import private_resident_witness

            if private_resident_witness.enabled(private, bridge.field_windows):
                private_resident_witness.bind(
                    http, bridge, config_bytes=config_bytes, template_sha256=bridge.template_sha256,
                    service_file=__file__, admission_file=private_field_admission.__file__,
                )
        threading.Thread(target=bridge.serve_jobs, args=(reply,), daemon=True).start()
        http.serve_forever()


if __name__ == "__main__":
    main()
