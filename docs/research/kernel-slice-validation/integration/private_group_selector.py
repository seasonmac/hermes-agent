"""Attach independently measured selector diagnostics to an existing parent group outcome."""

from contextlib import closing
import json
import re

from collab_runtime.store import digest, record


OPTIONS = ("group_selector_preflight_v1", "group_selector_preflight_v2")
EVENT = "private_selector_preflight_returned"


def enabled(config):
    flags = [name for name in OPTIONS if name in config]
    if not flags:
        return False
    if (
        len(flags) != 1
        or config[flags[0]] is not True
        or config.get("private_acceptance_coverage_v1") is not True
    ):
        raise ValueError(
            "select exactly one selector preflight protocol and enable private acceptance coverage"
        )
    return True


def candidates(state, parent):
    from private_group_reference import source_db

    with closing(source_db(state)) as db:
        rows = db.execute(
            "SELECT child,result,evidence FROM private_child_assignments WHERE parent=? ORDER BY ordinal",
            (parent,),
        ).fetchall()
    for child, raw, returned in rows:
        if raw is None:
            continue
        item = json.loads(raw)
        if (
            item["mission"] != child
            or digest(item) != json.loads(returned)["result_sha256"]
        ):
            raise ValueError(
                "parent selector source differs from the registered child return"
            )
        if (
            item.get("release_blocked") == "browser_smoke_failed"
            and item.get("prior_development", {}).get("release_blocked")
            == "browser_smoke_failed"
        ):
            candidate = item["candidate"]["sha256"]
            if not re.fullmatch("[0-9a-f]{64}", candidate):
                raise ValueError("invalid private selector source candidate")
            yield item["mission"], candidate


def stage_path(state, child, candidate):
    return state.with_name(".selector-" + digest([state.name, child, candidate]))


def evidence(original, links):
    if not links:
        return original
    return digest(
        dict(original_evidence_sha256=original, independent_selector_preflights=links)
    )


def read_returns(state, parent):
    from private_group_reference import source_db

    with closing(source_db(state)) as db:
        rows = db.execute(
            "SELECT subject,details FROM journal WHERE mission=? AND event=? ORDER BY seq",
            (parent, EVENT),
        ).fetchall()
    saved = {}
    for subject, raw in rows:
        if subject in saved:
            raise ValueError("duplicate independent selector return")
        saved[subject] = json.loads(raw)
    return saved


def checked(state, config, *, dispatch, allow_unstarted=False):
    from private_selector_preflight import (
        NotEligible,
        audit_stage,
        inspect_source,
        run_stage,
    )

    parent = config["mission"]
    saved = read_returns(state, parent)
    links = []
    for child, candidate in candidates(state, parent):
        stage = stage_path(state, child, candidate)
        try:
            desc = inspect_source(state, child, candidate)
        except NotEligible:
            if child in saved or stage.exists():
                raise ValueError(
                    "recorded independent selector source lost eligibility"
                )
            continue
        previous = saved.pop(child, None)
        if previous is None and not dispatch:
            if allow_unstarted and not stage.exists():
                continue
            raise ValueError("missing required independent selector return")
        version = 2 if config.get("group_selector_preflight_v2") else 1
        if previous is None:
            if version == 2:
                run_stage(state, stage, child, candidate, protocol=2)
            else:
                run_stage(state, stage, child, candidate)
        stage_contract = json.loads((stage / "contract.json").read_bytes())
        if (
            stage_contract.get("selector_protocol", 1) != version
            or "reuse_plan" in stage_contract
        ):
            raise ValueError(
                "selector stage protocol or plan source differs from the group contract"
            )
        result = audit_stage(state, stage, child, candidate)
        if (
            result.get("scope") != "private_selector_preflight"
            or result.get("source") != desc
            or result.get("reviewer") == desc["author"]
            or result.get("verdict") not in ("PASS", "HOLD")
            or result.get("reviewer") not in ("mac", "ubuntu")
        ):
            raise ValueError("invalid independent private selector outcome")
        link = dict(
            child=child,
            candidate=candidate,
            source_sha256=digest(result["source"]),
            result_sha256=digest(result),
            **({"selector_protocol": version} if version == 2 else {}),
            reviewer=result["reviewer"],
            verdict=result["verdict"],
        )
        if previous is not None:
            if previous != link:
                raise ValueError(
                    "independent selector result differs from the returned evidence"
                )
        else:
            from collab_runtime.kernel import Kernel

            with Kernel(state / "mission.sqlite").store.transaction() as db:
                earlier = db.execute(
                    "SELECT details FROM journal WHERE mission=? AND event=? AND subject=?",
                    (parent, EVENT, child),
                ).fetchone()
                if not earlier:
                    record(db, parent, EVENT, child, **link)
                elif json.loads(earlier[0]) != link:
                    raise ValueError("conflicting concurrent selector return")
        links.append(link)
    if saved:
        raise ValueError(
            "parent retained an independent selector result without its original child"
        )
    return links


def audit(state, config, *, allow_unstarted=False):
    return checked(state, config, dispatch=False, allow_unstarted=allow_unstarted) if enabled(config) else []


def attach(state, config, original, *, technical_exit=False):
    if not enabled(config):
        return original
    links = checked(state, config, dispatch=not technical_exit, allow_unstarted=technical_exit)
    if not links:
        return original
    notes = [
        f"{r['child']} 独立定位复检 {r['verdict']}（{r['reviewer']}）" for r in links
    ]
    return dict(
        original,
        body=original["body"] + "\n" + "；".join(notes) + "。原包保留原发布裁决。",
        selector_preflight=links,
        evidence_sha256=evidence(original["evidence_sha256"], links),
    )
