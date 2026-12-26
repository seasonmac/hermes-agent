"""Carry candidate-linked source observations across authorized rounds, including source stops."""
from hashlib import sha256
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from collab_runtime.native_review import _terminal
from collab_runtime.store import digest, record
from private_mission_transport import submission_receipt_digest


REPUBLICATION = "group_d5_source_republication_v1"


def record_key(url, *, stack_question=False):
    """A public request keeps its identity across API and web views of the same record."""
    if stack_question:
        from private_stack_question_identity import web_key
        if key := web_key(url):
            return f"se:{key[0]}:{key[1]}"
    p = urlsplit(url)
    host = p.hostname
    path = p.path.rstrip("/")
    if host == "api.stackexchange.com":
        m = re.fullmatch(r"/2\.\d+/questions/(\d+)(/answers)?", path)
        site = parse_qs(p.query).get("site", [])
        if m and len(site) == 1:
            return f"se:{site[0].lower()}:{m[1]}" + (m[2] or "")
    if host and (host.endswith(".stackexchange.com") or host in ("stackoverflow.com", "superuser.com",
                                                                  "serverfault.com", "askubuntu.com", "mathoverflow.net")):
        m = re.match(r"/(?:questions|q)/(\d+)(?:/|$)", path)
        if m:
            site = host.removesuffix(".stackexchange.com") if host.endswith(".stackexchange.com") else host.split(".")[0]
            return f"se:{site}:{m[1]}"
    if host in ("github.com", "api.github.com"):
        m = re.fullmatch(r"(?:/repos)?/([^/]+)/([^/]+)/issues/(\d+)(/comments)?", path)
        if m:
            return f"gh:{m[1].lower()}/{m[2].lower()}:{m[3]}" + (m[4] or "")
    return url


def primary_error(proposal, indexes, *, issue_identity=False, stack_question=False):
    from private_primary_evidence_identity import candidate
    url = proposal.get("primary_request_url")
    sources = proposal.get("sources")
    try:
        selected = candidate(proposal, stack_question=stack_question) if issue_identity else None
    except ValueError as error:
        return str(error)
    if not isinstance(url, str) or not isinstance(sources, list) or (url not in sources and not selected):
        return "primary_request_url must identify the firsthand request in the original citations"
    try:
        p = urlsplit(url)
        if p.scheme != "https" or not p.hostname or (p.netloc, p.path) in {
            (urlsplit(index).netloc, urlsplit(index).path) for index in indexes
        } or record_key(url).endswith(("/answers", "/comments")):
            return "a discovery index or supporting discussion cannot identify the primary user request"
    except ValueError:
        return "primary_request_url must be a valid public record URL"
    return None


def review_context(config):
    history = config.get("group_opportunity_history_v1")
    if REPUBLICATION in config and not all(config.get(flag) is True for flag in (
        "group_evidence_handoff_v1", "group_primary_evidence_identity_v1", "group_stack_question_identity_v1",
    )):
        raise ValueError("D5 republication requires the existing firsthand source review")
    if config.get("group_evidence_handoff_v1") is not True:
        return history
    from private_primary_evidence_identity import FLAG
    from private_review_evidence_handoff import FLAG as quote_view
    context = dict(history or {"previous_rounds": []}, group_evidence_handoff_v1=True,
                   **({FLAG: True} if config.get(FLAG) is True else {}),
                   **({quote_view: True} if config.get(quote_view) is True else {}),
                   **({"group_stack_question_identity_v1": True} if config.get("group_stack_question_identity_v1") is True else {}),
                   discovery_indexes=[r["url"] for r in config.get("public_request_channels", [])])
    context.pop("source_chains", None)
    if REPUBLICATION in config:
        from d5_source_republication import project
        context["source_chains"] = project(config[REPUBLICATION])
    return context


def requested_input(stage, payload, history=None, *, issue_identity=False, stack_question=False):
    text = ""
    if stage == "proposal":
        text = (" Include primary_request_url (the exact cited firsthand user request) and evidence_gap "
                "(the factual question to resolve). Indexes and alternative products are supporting sources. "
                "Return stop_reason if the request cannot be identified.")
        if limits := payload.get("worker_limits"):
            payload = dict(payload, worker_limits=dict(limits, final_shapes=[
                shape + ["primary_request_url", "evidence_gap"] if "proposal" in shape else shape
                for shape in limits["final_shapes"]]))
    if history and stage in ("plan", "proposal"):
        text += (" Compare investigations in previous_rounds[].proposals[], including unadmitted ones. "
                 "For the same request, investigate a concrete unresolved gap with new firsthand material. "
                 "A new visit, wording, quota, views or different URL for the same record adds no evidence. "
                 "If no distinct request or verifiable change is supported, stop with your evidence and reason.")
        if any("challenger_observations" in r for r in history.get("previous_rounds", [])):
            text += (" In challenger_observations, distinguish the peer's attributed opinion from its recorded "
                     "reads. Use the earlier findings to identify what remains unverified. A historical read "
                     "is not a new observation in this round. Choose independently whether to investigate.")
    if stage == "independent-review":
        text += (" For any PASS, supply request_quote, a literal excerpt from the frozen primary_request_url "
                 "that expresses the requester's need. An index, product description or unrelated excerpt "
                 "cannot establish a firsthand request. Use HOLD for insufficient evidence.")
    if history and stage == "independent-review":
        text += (" For later investigations compare the primary record with the full previous history. "
                 "For a repeated primary request under the same group only changed_evidence is eligible: supply prior_investigation "
                 "(latest matching proposal result_sha256), gap (exact entry in its investigation.gaps), "
                 "evidence_sha256 (one new frozen source hash), and evidence_quote (a newly observed literal "
                 "passage that resolves that gap). Explain how it resolves the gap in difference. If uncertain, HOLD.")
    if issue_identity and stage == "proposal":
        text += (" For a GitHub issue, you may cite its exact single-issue API source and use the exact "
                 "html_url from that document as primary_request_url. Comments and search results cannot "
                 "substitute for the issue itself.")
    if stack_question and stage == "proposal":
        text += (" For a Stack Exchange question, cite the exact single-question API URL and copy link from "
                 "its sole matching question into primary_request_url, or use the cited API URL itself. "
                 "Read the question itself. Indexes and answer listings do not establish its identity.")
    if stack_question and stage == "independent-review" and payload.get("primary_request_evidence", {}).get("source_url", "").startswith("https://api.stackexchange.com/"):
        text += (" primary_request_evidence identifies the verified single-question API document. Check "
                 "request_quote against that question's title or body and decide independently.")
    elif issue_identity and stage == "independent-review" and payload.get("primary_request_evidence"):
        text += (" primary_request_evidence identifies the frozen API document containing the same issue. "
                 "Quote the requester's words from its title or body in request_quote.")
    return dict(payload, response_contract=payload["response_contract"] + text) if text else payload


def cited(proposal):
    urls = proposal.get("sources")
    return [u for u in urls if isinstance(u, str)] if isinstance(urls, list) else []


def preserve(run, attempt, packet, receipt, answer, route):
    from private_evidence_handoff import EvidenceGap, capture_set
    from private_mission import save

    proposal = packet["payload"].get("original_proposal", answer)
    receipt_pin = submission_receipt_digest(receipt)
    with run.kernel.store.transaction() as db:
        previous = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event='investigation_reads'",
                              (attempt.mission, attempt.attempt_id)).fetchone()
        if previous:
            if json.loads(previous[0])["receipt_sha256"] != receipt_pin:
                raise ValueError("research receipt changed after investigation")
            return
        captures = []
        urls = cited(proposal)
        retained_indexes = {}
        def read_capture(cap):
            if cap["sha256"] in retained_indexes:
                return retained_indexes[cap["sha256"]]
            return route.capture(packet, cap)

        if (run.config.get("group_citation_handoff_v1") is True and "slots" in run.config.get("challenge_stop", {})
                and answer.get("stop_reason")):
            from private_challenger_handoff import scoped_captures
            from private_evidence_handoff import exact_capture
            def read_index(cap):
                try:
                    selection = capture_set([cap["url"]], {"captures":[cap]}, read_capture)
                except EvidenceGap:
                    return None
                raw = selection[cap["url"]][0]
                retained_indexes[cap["sha256"]] = raw
                return raw
            selected = scoped_captures(run.config, packet["payload"], receipt["captures"], read_index)
            urls = [cap["url"] for cap in selected if exact_capture(cap)]
        for url in dict.fromkeys(urls):
            try:
                item = capture_set([url], receipt, read_capture)
            except EvidenceGap:
                continue
            raw, cap = item[url]
            path = run.state / "investigation-sources" / cap["sha256"]
            if path.exists():
                if path.read_bytes() != raw:
                    raise ValueError("earlier investigation public bytes changed")
            else:
                save(path, raw)
            captures.append(dict(url=url, sha256=cap["sha256"], length=len(raw)))
        record(db, attempt.mission, "investigation_reads", attempt.attempt_id,
               receipt_sha256=receipt_pin, captures=captures)


def material(url, raw):
    """Stable evidence text from structured primary documents. Drop visit metadata."""
    key = record_key(url)
    if key.startswith("se:") and urlsplit(url).hostname == "api.stackexchange.com":
        try:
            data = json.loads(raw)
        except (UnicodeError, ValueError):
            return []
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return []
        rows = data["items"]
        qid = int(key.split(":")[-1].split("/")[0])
        if not all(isinstance(r, dict) and r.get("question_id") == qid for r in rows):
            return []
        return [r[k] for r in rows for k in ("title", "body") if isinstance(r.get(k), str)]
    if key.startswith("gh:") and urlsplit(url).hostname == "api.github.com":
        try:
            data = json.loads(raw)
        except (UnicodeError, ValueError):
            return []
        rows = data if isinstance(data, list) else [data]
        return [r[k] for r in rows if isinstance(r, dict) for k in ("title", "body") if isinstance(r.get(k), str)]
    return [raw.decode("utf-8", "replace")]


def attach_investigation(db, state, child, result, proposals, *, stack_question=False):
    rows = db.execute("SELECT id,step FROM attempts WHERE mission=? AND step IN ('proposal','proposal-revision') "
                      "AND state='completed' ORDER BY rowid", (child,)).fetchall()
    captures = []
    reviewed = None
    proposal = {}
    for aid, stage in rows:
        actor, response, payload = _terminal(db, child, aid)
        if "proposal" in response and (not proposal or stage == "proposal"):
            proposal = response
        if stage == "proposal-revision" and not payload.get("original_proposal") and proposal != response:
            continue
        mark = db.execute("SELECT details FROM journal WHERE mission=? AND event='investigation_reads' AND subject=?",
                          (child, aid)).fetchone()
        if not mark:
            continue
        receipt = json.loads((state/"receipts"/(digest(aid)+".json")).read_bytes())
        if (json.loads(mark[0])["receipt_sha256"] != submission_receipt_digest(receipt)
                or receipt["native_id"] != actor["native_id"]):
            raise ValueError("earlier investigation receipt differs from committed source evidence")
        for cap in json.loads(mark[0])["captures"]:
            if not any(c.get("url") == c.get("requested_url") == cap["url"] and c.get("sha256") == cap["sha256"]
                       and c.get("bytes") == cap["length"] and c.get("status") == 200 and c.get("truncated") is False
                       for c in receipt["captures"]):
                raise ValueError("candidate source differs from its native receipt")
            raw = (state/"investigation-sources"/cap["sha256"]).read_bytes()
            if len(raw) != cap["length"] or sha256(raw).hexdigest() != cap["sha256"]:
                raise ValueError("earlier investigation public bytes changed")
            parts = material(cap["url"], raw)
            visible = "\n".join(parts)
            captures.append(dict(url=cap["url"], record=record_key(cap["url"], stack_question=stack_question), sha256=cap["sha256"],
                                 attempt=aid, material_sha256=digest(parts), excerpt=visible[:1600], complete_text=len(visible) <= 1600))
    if not proposal:
        return
    review = result.get("decision", {}).get("review_attempt") or result.get("raw_review", {}).get("attempt")
    if review:
        _, _, inputs = _terminal(db, child, review)
        reviewed = inputs.get("proposer_evidence_handoff")
    gaps = [g for g in (proposal.get("evidence_gap"), *(reviewed or {}).get("unresolved", []),
                        result.get("reason"), result.get("archive_reason"), result.get("decision", {}).get("reason"))
            if isinstance(g, str) and g.strip()]
    primary = proposal.get("primary_request_url")
    entry = next((p for p in proposals if p["child"] == child), None)
    if entry is None:
        entry = dict(child=child, sources=result.get("sources", []))
        proposals.append(entry)
    entry.update(proposal=proposal["proposal"][:300], work_sha256=digest(proposal.get("work_item")),
                 starts=result["development_starts"], result_sha256=digest(result))
    if "release_blocked" in result:
        entry["release_blocked"] = result["release_blocked"]
    entry["investigation"] = dict(primary_request_url=primary,
        primary_record=record_key(primary, stack_question=stack_question) if isinstance(primary,str) else None,
        proposal_sha256=digest(proposal), gaps=list(dict.fromkeys(gaps)), captures=captures,
        missing_citations=[u for u in cited(proposal) if u not in {c["url"] for c in captures}])
    if reviewed:
        entry["investigation"]["reviewed_handoff"] = reviewed


def check_primary(context, packet, vote, source_bytes, *, review_payload=None):
    proposal = packet["proposal"]
    from private_primary_evidence_identity import FLAG, verified
    enabled = context.get(FLAG) is True
    stack_question = context.get("group_stack_question_identity_v1") is True
    if reason := primary_error(proposal, context["discovery_indexes"], issue_identity=enabled, stack_question=stack_question):
        raise ValueError(reason)
    primary = proposal["primary_request_url"]
    parts = None
    binding = None
    if enabled:
        binding = verified(proposal, source_bytes, frozen_sources=packet["sources"], stack_question=stack_question)
        if binding:
            primary = binding["source_url"]
            from private_review_evidence_handoff import FLAG as quote_view, question_passages
            if context.get(quote_view) is True:
                parts = question_passages(binding, source_bytes)
                if parts is not None and review_payload is not None and (
                    review_payload.get("primary_request_evidence") != binding or
                    review_payload.get("primary_request_passages") != parts
                ):
                    raise ValueError("independent review passages differ from the frozen primary question")
    if "source_chains" in context:
        from d5_source_republication import SUPPORTED_RECORD, unresolved
        key = record_key(primary, stack_question=stack_question)
        if root := context["source_chains"]["roots"].get(key):
            raise ValueError(f"firsthand review requires the verified original source {root} of this republication")
        if SUPPORTED_RECORD.fullmatch(key) and binding is None:
            raise ValueError("firsthand republication review requires an exact direct API capture")
        if unresolved(primary, source_bytes.get(primary, b""), key):
            raise ValueError("primary request includes a republication declaration awaiting original-source verification")
    request_quote = vote.get("request_quote")
    if parts is None:
        parts = material(primary, source_bytes.get(primary, b""))
    if not isinstance(request_quote, str) or not request_quote.strip() or not any(request_quote in p for p in parts):
        raise ValueError("independent reviewer must identify the firsthand request in its frozen source")
    return primary


def archived_material(db, history):
    """Retrieve full authenticated text only when the bounded handoff excerpt is incomplete."""
    state = Path(db.execute("PRAGMA database_list").fetchone()[2]).parent
    if state.name.endswith(".stop-review"):
        state = state.with_name(state.name.removesuffix(".stop-review"))
    root = state.parent if history.get("round_number", 1) > 1 else state
    roots = [root]
    if history.get("previous_group"):
        cfg = json.loads((root / "contract.json").read_bytes())
        roots.append(Path(cfg["previous_group_ref"]["state"]))

    def read(source):
        pin = source["sha256"]
        if not re.fullmatch("[0-9a-f]{64}", pin):
            raise ValueError("invalid earlier investigation digest")
        for group in roots:
            for folder in (group, group/"opportunity-round-1", group/"opportunity-round-2"):
                for state in (folder, folder.with_name(folder.name+".stop-review")):
                    path = state/"investigation-sources"/pin
                    if path.is_file():
                        raw = path.read_bytes()
                        if sha256(raw).hexdigest() != pin:
                            raise ValueError("earlier investigation public bytes changed")
                        return "\n".join(material(source["url"], raw))
        raise ValueError("earlier investigation public bytes unavailable")
    return read


def check_evidence(context, packet, vote, source_bytes, prior_reader=None, *, primary_source=None):
    proposal, sources = packet["proposal"], packet["sources"]
    primary = proposal["primary_request_url"]
    prior = [c for r in context["previous_rounds"] for c in r["proposals"] if c.get("investigation")]
    if not prior and not context["previous_rounds"]:
        return
    key = record_key(primary, stack_question=context.get("group_stack_question_identity_v1") is True)
    source = primary_source or primary
    primary_sha = sha256(source_bytes[source]).hexdigest()
    material_sha = digest(material(source, source_bytes[source]))
    roots = context.get("source_chains", {}).get("roots", {})

    def same_primary(investigation):
        previous = investigation["primary_record"]
        if roots.get(previous, previous) == roots.get(key, key):
            return True
        # Distinct known record IDs survive identical boilerplate. Compare the
        # primary capture only; shared supporting sources do not identify a need.
        for cap in investigation["captures"]:
            if cap["record"] != previous:
                continue
            if cap["sha256"] == primary_sha or (cap["material_sha256"] == material_sha and
                    (key.startswith("https:") or previous.startswith("https:"))):
                return True
        return False

    same = [c for c in prior if same_primary(c["investigation"])]
    if any(digest(proposal["work_item"]) == c.get("work_sha256") for c in prior):
        raise ValueError("additional opportunity repeats the frozen work")
    if not isinstance(vote.get("difference"), str) or not vote["difference"].strip():
        raise ValueError("independent comparison is missing")
    if not same:
        if vote.get("novelty") != "different_need":
            raise ValueError("independent reviewer must identify a different user need")
        return
    previous = same[-1]
    quote, witnesses = vote.get("evidence_quote"), vote.get("evidence_sha256")
    if (vote.get("novelty") != "changed_evidence" or vote.get("prior_investigation") != previous["result_sha256"]
            or vote.get("gap") not in previous["investigation"]["gaps"] or not isinstance(witnesses,list)
            or len(witnesses) != 1 or not isinstance(quote,str) or not quote.strip()):
        raise ValueError("repeated primary request requires independent evidence resolving its earlier gap")
    observed = [s for c in same for s in c["investigation"]["captures"]]
    if not any(
        src["sha256"] == witnesses[0]
        and not _republication_witness(context, src["url"], source_bytes.get(src["url"], b""))
        and new_passage(src, quote, source_bytes.get(src["url"], b""), observed, context["discovery_indexes"],
                        prior_reader, roots=roots)
        for src in sources
    ):
        raise ValueError("earlier gap has no newly witnessed material in a frozen citation")


def _republication_witness(context, url, raw):
    if "source_chains" not in context:
        return False
    from d5_source_republication import unresolved
    key = record_key(url, stack_question=True)
    return key in context["source_chains"]["roots"] or unresolved(url, raw, key)


def new_passage(source, quote, raw, observed, indexes, prior_reader=None, *, roots=None):
    url = source["url"]
    if url in indexes or any(s["sha256"] == source["sha256"] for s in observed):
        return False
    if not any(quote in part for part in material(url, raw)):
        return False
    key = record_key(url)
    roots = roots or {}
    old = [s for s in observed if roots.get(s["record"], s["record"]) == roots.get(key, key)]
    if any(quote in s["excerpt"] or (not s["complete_text"] and (not prior_reader or quote in prior_reader(s))) for s in old):
        return False
    # A changed unstructured revisit can be noise. Require a new source or a
    # changed substantive field in a recognized record.
    return not old or (key.startswith(("se:", "gh:")) and urlsplit(url).hostname in
                       ("api.stackexchange.com", "api.github.com"))
