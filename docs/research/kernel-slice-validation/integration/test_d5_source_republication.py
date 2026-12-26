"""Replay attributed cross-site copies through the frozen Stage 2 evidence gate."""

from hashlib import sha256
import json

import pytest

import private_mission
from private_feishu_service import run_private
from private_investigation_history import check_evidence, check_primary, review_context
from test_incremental_source_history import DAY1, DAY2, REPO, STACK, archive, issue, window
from test_private_group_evidence_preflight import StackQuestionStation
from test_private_group_source_supplement import setup_routes


FLAG = "group_d5_source_republication_v1"
SOURCE = "https://github.com/example/notes/issues/42"
COPY = "https://softwarerecs.stackexchange.com/questions/37/offline-reading"
QUOTE = StackQuestionStation.quote
DECLARATION = f"Originally published at: {SOURCE}"
BODY = f"<p>{DECLARATION}</p><p>{QUOTE}</p>"


def pin(raw):
    return sha256(raw).hexdigest()


def evidence(identity, captured, row):
    version = json.dumps([row["title"], row["body"]], ensure_ascii=False).encode()
    return {"identity": identity, "capture_sha256": captured["sha256"], "text_sha256": pin(version)}


def window_ref(manifest):
    return {"path": manifest.name, "sha256": pin(manifest.read_bytes())}


def declaration_archive(root, *, body=BODY, declaration=DECLARATION, quote=QUOTE):
    original = issue(title="Read a saved observation", body=QUOTE)
    copy = dict(question_id=37, title="Read a saved observation", link=COPY, body=body)
    src = archive(root / "origin.json", "github", REPO + "/42", original)
    clone = archive(root / "copy.json", "stack", STACK, {"items": [copy], "has_more": False})
    manifest = window(root, DAY1, [src, clone])

    sidecar = {
        "schema": "hermes-d5-source-republication-v1",
        "reviewer": "reviewer:archivist",
        "windows": [window_ref(manifest)],
        "relations": [{
            "original": evidence("gh:example/notes:42", src, original),
            "repost": evidence("se:softwarerecs:37", clone, copy),
            "declaration": declaration,
            "request_quote": quote,
        }],
    }
    return sidecar


def pointer(root, sidecar):
    path = root / "relations.json"
    path.write_text(json.dumps(sidecar))
    return {"path": str(path), "sha256": pin(path.read_bytes()), "reviewer": sidecar["reviewer"]}


def config(binding):
    return {FLAG: binding, "group_evidence_handoff_v1": True,
            "group_primary_evidence_identity_v1": True, "group_stack_question_identity_v1": True}


def test_frozen_archive_supplies_one_attributed_source_chain(tmp_path):
    binding = pointer(tmp_path, declaration_archive(tmp_path))
    chains = review_context(config(binding))["source_chains"]
    assert chains["receipt_sha256"] == binding["sha256"]
    assert chains["reviewer"] == "reviewer:archivist"
    assert chains["roots"] == {"se:softwarerecs:37": "gh:example/notes:42"}
    assert str(tmp_path) not in json.dumps(chains)


@pytest.mark.parametrize("body", [f"<p>Relevant project: {SOURCE}</p><p>{QUOTE}</p>", f"<p>{QUOTE}</p>",
                                  f'<p hidden>{DECLARATION}</p><p>{QUOTE}</p>',
                                  f"<blockquote>{DECLARATION}</blockquote><p>{QUOTE}</p>"])
def test_a_reference_similar_text_or_non_author_prose_cannot_create_a_chain(tmp_path, body):
    binding = pointer(tmp_path, declaration_archive(tmp_path, body=body))
    with pytest.raises(ValueError, match="republication declaration"):
        review_context(config(binding))


def test_reviewer_claim_must_bind_both_original_request_versions(tmp_path):
    record = declaration_archive(tmp_path, quote="An uncaptured user task.")
    with pytest.raises(ValueError, match="request quote"):
        review_context(config(pointer(tmp_path, record)))


@pytest.mark.parametrize("kind", ["wrong-text-version", "missing-origin", "receipt-changed", "reviewer-mismatch"])
def test_source_chain_requires_preserved_original_and_trusted_attribution(tmp_path, kind):
    record = declaration_archive(tmp_path)
    if kind == "wrong-text-version":
        record["relations"][0]["original"]["text_sha256"] = "0" * 64
    binding = pointer(tmp_path, record)
    if kind == "missing-origin":
        (tmp_path / "origin.json").unlink()
    elif kind == "receipt-changed":
        (tmp_path / "relations.json").write_text("{}")
    elif kind == "reviewer-mismatch":
        binding["reviewer"] = "reviewer:another"
    with pytest.raises((ValueError, FileNotFoundError)):
        review_context(config(binding))


@pytest.mark.parametrize("changed", [False, True])
def test_multiple_windows_join_only_at_the_same_intermediate_request(tmp_path, changed):
    record = declaration_archive(tmp_path)
    (tmp_path / "window.json").rename(tmp_path / "first-window.json")
    record["windows"][0]["path"] = "first-window.json"
    source = record["relations"][0]["repost"]
    third_body = f"Originally published at: {COPY}\n\n{QUOTE}"
    third = issue(body=third_body)
    third.update(number=43, url=REPO + "/43", html_url=SOURCE.removesuffix("42") + "43")
    captures = [archive(tmp_path / "third.json", "github", REPO + "/43", third)]
    if changed:
        refreshed = dict(question_id=37, title="Edited Stack title", link=COPY, body=BODY)
        cap = archive(tmp_path / "updated-copy.json", "stack", STACK, {"items": [refreshed], "has_more": False})
        captures.append(cap)
        source = evidence("se:softwarerecs:37", cap, refreshed)
    record["windows"].append(window_ref(window(tmp_path, DAY2, captures)))
    record["relations"].append(dict(original=source, repost=evidence("gh:example/notes:43", captures[0], third),
                                    declaration=f"Originally published at: {COPY}", request_quote=QUOTE))
    binding = pointer(tmp_path, record)
    if changed:
        with pytest.raises(ValueError, match="different request versions"):
            review_context(config(binding))
    else:
        assert review_context(config(binding))["source_chains"]["roots"] == {
            "se:softwarerecs:37": "gh:example/notes:42", "gh:example/notes:43": "gh:example/notes:42",
        }


def test_cyclic_attributions_have_no_firsthand_root(tmp_path):
    record = declaration_archive(tmp_path)
    original = issue(body=f"Originally published at: {COPY}\n\n{QUOTE}")
    cap = archive(tmp_path / "origin.json", "github", REPO + "/42", original)
    copied_raw = (tmp_path / "copy.json").read_bytes()
    stack = archive(tmp_path / "copy.json", "stack", STACK, copied_raw)
    record["windows"] = [window_ref(window(tmp_path, DAY1, [cap, stack]))]
    edge = record["relations"][0]
    edge["original"] = evidence("gh:example/notes:42", cap, original)
    record["relations"].append(dict(original=edge["repost"], repost=edge["original"],
                                    declaration=f"Originally published at: {COPY}", request_quote=QUOTE))
    with pytest.raises(ValueError, match="cyclic"):
        review_context(config(pointer(tmp_path, record)))


def test_pinned_copied_record_may_be_cited_but_original_remains_the_firsthand_witness(tmp_path):
    binding = pointer(tmp_path, declaration_archive(tmp_path))
    original, repost = REPO + "/42", StackQuestionStation.primary
    sources = {original: (tmp_path / "origin.json").read_bytes(), repost: (tmp_path / "copy.json").read_bytes()}
    packet = {
        "proposal": {"primary_request_url": SOURCE, "sources": list(sources)},
        "sources": [{"url": url, "sha256": pin(raw), "length": len(raw)} for url, raw in sources.items()],
    }
    assert check_primary(review_context(config(binding)), packet, {"request_quote": QUOTE}, sources) == original


@pytest.mark.parametrize("url", [SOURCE, REPO + "/42?view=unbound"])
def test_unbound_same_platform_alias_cannot_supply_original_credit_when_opted_in(tmp_path, url):
    binding = pointer(tmp_path, declaration_archive(tmp_path))
    raw = json.dumps(issue(body=QUOTE)).encode() if url.startswith(REPO) else QUOTE.encode()
    packet = {
        "proposal": {"primary_request_url": url, "sources": [url]},
        "sources": [{"url": url, "sha256": pin(raw), "length": len(raw)}],
    }
    vote = {"request_quote": QUOTE}
    legacy = {key: value for key, value in config(binding).items() if key != FLAG}
    assert check_primary(review_context(legacy), packet, vote, {url: raw}) == url
    with pytest.raises(ValueError, match="exact direct API capture"):
        check_primary(review_context(config(binding)), packet, vote, {url: raw})


@pytest.mark.parametrize("claimed", ["root", "repost", "unbound-new-alias", "new-firsthand"])
def test_previously_seen_chain_is_not_new_evidence_when_read_at_another_site(tmp_path, claimed):
    binding = pointer(tmp_path, declaration_archive(tmp_path))
    original, repost = REPO + "/42", StackQuestionStation.primary
    new_quote = "I need to keep multiple saved observations on one device."
    raw = json.dumps(issue(body=QUOTE + "\n\n" + new_quote)).encode()
    alias = SOURCE.removesuffix("42") + "77"
    sources = {original: raw, repost: (tmp_path / "copy.json").read_bytes(), alias: new_quote.encode()}
    packet = {
        "proposal": {"primary_request_url": SOURCE, "sources": list(sources), "work_item": {"task": "Falsify gap"}},
        "sources": [{"url": url, "sha256": pin(raw), "length": len(raw)} for url, raw in sources.items()],
    }
    gap = "Do multiple saved observations matter?"
    prior = dict(result_sha256="a" * 64, investigation=dict(primary_record="se:softwarerecs:37", gaps=[gap],
        captures=[dict(record="se:softwarerecs:37", sha256="0" * 64, excerpt=QUOTE, complete_text=True)]))
    context = review_context(dict(config(binding), group_opportunity_history_v1={
        "previous_rounds": [{"proposals": [prior]}],
    }))
    witness = {"repost": repost, "unbound-new-alias": alias}.get(claimed, original)
    vote = dict(novelty="changed_evidence", difference="Assess the missed scope", gap=gap,
                prior_investigation=prior["result_sha256"],
                evidence_quote=new_quote if claimed in ("new-firsthand", "unbound-new-alias") else QUOTE,
                evidence_sha256=[pin(sources[witness])])
    if claimed == "new-firsthand":
        assert check_evidence(context, packet, vote, sources, primary_source=original) is None
    else:
        with pytest.raises(ValueError, match="no newly witnessed material"):
            check_evidence(context, packet, vote, sources, primary_source=original)


@pytest.mark.parametrize("attested", [True, False])
def test_normal_stage2_native_vote_cannot_use_a_copy_as_the_firsthand_request(tmp_path, monkeypatch, attested):
    class CopyStation(StackQuestionStation):
        def capture(self, packet, source):
            row = dict(question_id=37, link=COPY, title="Read a saved observation", body=BODY)
            return json.dumps(dict(items=[row], has_more=False)).encode()

        def invoke(self, argv, **kwargs):
            if "-c" not in argv and "approved_input" in json.loads(kwargs["input"])["payload"]:
                pytest.fail("a copied request started a build")
            return super().invoke(argv, **kwargs)

    _, inputs = setup_routes(monkeypatch, "index")
    nodes = {node: CopyStation(node, True) for node in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda route: nodes[route["hostname"]])
    sidecar = declaration_archive(tmp_path)
    if not attested:
        sidecar["relations"] = []
    binding = pointer(tmp_path, sidecar)
    inputs.update(config(binding), nodes={node: route.config for node, route in nodes.items()},
                  public_request_channels=[{"url": CopyStation.index}])
    state = tmp_path / "stage2"
    result = run_private(state, inputs)
    child, = json.loads((state / "observation.json").read_bytes())["projects"]
    assert child["raw_review"]["verdict"] == "PASS"
    assert child["development_starts"] == 0
    assert child["release_blocked"] == "unverified_new_opportunity"
    assert ("verified original source" if attested else "awaiting original-source verification") in child["reason"]
    review, = [payload for payload in nodes["mac"].submitted if "review_packet" in payload]
    assert review["group_opportunity_history"]["source_chains"]["receipt_sha256"] == binding["sha256"]
    for route in nodes.values():
        monkeypatch.setattr(route, "invoke", lambda *args, **kwargs: pytest.fail("cold replay invoked a worker"))
    assert run_private(state, inputs) == result
