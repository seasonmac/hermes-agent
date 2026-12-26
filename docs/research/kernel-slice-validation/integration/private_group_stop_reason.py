"""Project an audited private investigation finding into the group's language."""

from collab_runtime.store import digest

QUOTE_WITHDRAWN = "原评审者补正引文时撤回了准入意见"

NATIVE_FINDINGS = {
    "NO_PRIMARY": "缺少直接描述该需求的一手资料",
    "EXISTING_SOLUTION": "已有方案已能满足原需求",
    "COUNTEREVIDENCE": "已有反证，现有资料不足以支持提案",
    "UNTESTABLE": "私有环境无法独立验证必要条件",
    "NO_MATERIAL_CHANGE": "同一需求没有能解决此前疑点的新证据",
    "INSUFFICIENT": "已有资料不足以证明该需求仍未解决",
}

# Only release a known classification. Native reasoning, excerpts and URLs stay private.
CHECKS = (
    (("quote supplement has no remaining budget",), "补正引文所需的评审回合额度已用尽"),
    (("quote supplement ended without a valid native response",), "原评审者未交回有效的引文补正回执"),
    (("quote supplement changed the frozen vote or revision",), "引文补正改变了已冻结的评审意见或版本"),
    (("quote supplement did not establish a literal primary request quote",), "补交的引文无法在原始需求中逐字核对"),
    (("quote supplement was stopped by the original reviewer",), "原评审者停止补正引文"),
    (("quote supplement was withdrawn by the original reviewer",), QUOTE_WITHDRAWN),
    (("original proposal has no completed, valid native decision",), "原调查回合结束时没有形成可核验的提案"),
    (("source recheck ended without",), "补查回合结束时没有形成有效的证据回执"),
    (("unknown source presentation", "source presentation cannot be reproduced"), "无法从原始资料重现调查者看到的内容"),
    (("proposal_sha256 differs",), "补查回执未绑定原提案"),
    (("evidence response must contain only",), "补查回执的结构不符合已冻结的证据交接约定"),
    (("observation citation mismatch", "observations require"), "证据回执没有逐项对应原提案引用"),
    (("observation field ",), "所选字段无法在调查者看到的资料和原始取证记录中同时核实"),
    (("primary_request_url observation",), "选中的材料未能核实为请求者自己陈述的需求"),
    (("quote is absent",), "引文无法在已取回的原始资料中核对"),
    (("unexpected recheck GET", "duplicate recheck GET"), "补查请求和指定的原始来源不一致"),
    (("missing exact GET", "GET failed", "proposal lacks firsthand"), "缺少对原提案引用地址的成功取证记录"),
    (("redirect or different final URL",), "取证最终地址与原引用不一致"),
    (("truncated or incomplete response", "missing valid byte count or digest", "capture bytes"), "原始资料不完整或摘要无法核对"),
    (("counterevidence must", "unresolved must"), "补查回执未按约定交代反证或尚待解决的问题"),
    (("Stack Exchange question evidence does not identify",), "原始 API 响应无法核实所引用问题的站点、题号和链接"),
    (("GitHub issue evidence does not identify",), "原始 API 响应无法证明它与声明的用户需求是同一条 issue"),
    (("primary_request_url must", "a discovery index or supporting discussion"), "没有标明可核对的原始用户需求"),
    (("repeated primary request", "earlier gap has no newly witnessed material"), "重复调查同一原始需求，未核实能解决此前疑点的新证据"),
    (("independent reviewer must identify the firsthand",), "独立评审未能从原始资料中核实所引需求"),
    (("additional opportunity repeats",), "提案重复了此前的工单或引证"),
    (("independent reviewer must identify a different", "independent comparison is missing"), "独立评审未提供可核验的需求差异"),
)


def prompt(payload, *, citation_handoff=False):
    guidance = (
        " Use NO_PRIMARY when firsthand material fails to substantiate an eligible user request. "
        "Use UNTESTABLE when you found a real request but cannot verify the necessary capability "
        "in private QA. In your reasoning distinguish an unread source, an opened request, and "
        "a viable supported work item."
    ) if citation_handoff else ""
    return dict(payload, response_contract=payload["response_contract"] +
                " When returning a stop_reason or a HOLD reason, prefix your private explanation with the "
                "single applicable public classification in square brackets: " +
                ", ".join(NATIVE_FINDINGS) + ". The group sees only the classification. "
                "Select it from your own evidence. Keep your specific reasoning in the same field." + guidance)


def describe(outcome, *, citation_handoff=False):
    block = outcome.get("release_blocked")
    if block == "private_file_cases_unverified":
        return "未取得可核验的独立文件验收用例"
    if block == "independent_review_unavailable":
        reason = outcome["review_failure"]["reason"]
        return {"no_remaining_slot": "独立评审返回空响应，剩余额度不足以重试，未取得独立意见",
                "retry_empty": "独立评审重试仍返回空响应，未取得独立意见",
                "retry_unconfirmed": "独立评审重试回执未能确认，未取得独立意见",
                "retry_failed": "独立评审重试已确认失败，未取得独立意见"}[reason]
    if block in {"unverified_proposer_sources", "unverified_new_opportunity"}:
        reason = outcome.get("reason", "")
        for prefixes, explanation in CHECKS:
            if isinstance(reason, str) and reason.startswith(prefixes):
                return explanation
        return ("原提案的证据交接未通过" if block == "unverified_proposer_sources"
                else "无法核实与此前需求或证据的实质差异")
    decision = outcome.get("decision") or {}
    reason = outcome.get("archive_reason") or (decision.get("reason") if decision.get("verdict") == "HOLD" else None)
    finding = None
    if isinstance(reason, str) and reason.startswith("[") and "]" in reason:
        classification = reason[1:].partition("]")[0]
        finding = NATIVE_FINDINGS.get(classification)
        if citation_handoff:
            finding = {
                "NO_PRIMARY": "调查者未能用一手资料证实符合本轮条件的需求",
                "UNTESTABLE": "调查者认为私有环境无法独立验证所需能力",
            }.get(classification, finding)
    if decision.get("verdict") == "HOLD" and decision.get("review_attempt") == "turn:" + digest(
        [outcome["mission"], "independent-review-quote"]
    ):
        return QUOTE_WITHDRAWN + ("，" + finding if finding else "")
    return finding
