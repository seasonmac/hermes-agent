"""File acceptance must preserve the native reviewer, freeze, and private data boundary."""
import json
import sqlite3

from collab_runtime.store import digest

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.native_review import NativeReviewGate
from collab_runtime.release_gate import ReleaseGate
import private_file_acceptance as files


MISSION = "file-project"
SOURCE = "https://example.test/frozen"
WORK = {"acceptance_conditions": [
    {"condition": "Write upper-case text as a downloaded file", "input": "click", "expected": "Written",
     "file_io": True},
]}
RAW_CASES = {"file_cases": [
    {"case_id": "first", "fixture_id": "opaque-a", "condition": 1, "input": "once water\n", "expected": "ONCE WATER\n"},
    {"case_id": "second", "fixture_id": "opaque-b", "condition": 1, "input": "Deux lignes\né", "expected": "DEUX LIGNES\nÉ"},
]}

def office_projection(text):
    return [[{"text": text, "bold": True, "italic": False}]]


OFFICE_WORK = {"acceptance_conditions": [{
    "condition": "Convert the actual document to ODT while preserving its text and direct character styles.",
    "file_io": True, "office_formats": ["docx", "odt"],
    "input": json.dumps(office_projection("An example")), "expected": json.dumps(office_projection("An example")),
}]}


def test_bounded_office_requires_the_separate_frozen_mode_and_concrete_examples():
    from private_acceptance_coverage import assess_admission

    vote = {"coverage": [{"condition": 1, "supported": True, "method": "Inspect actual ODT after download."}]}
    assert assess_admission(OFFICE_WORK, vote)["missing"] == [1]
    assert assess_admission(OFFICE_WORK, vote, file_enabled=True)["missing"] == [1]
    assert not assess_admission(OFFICE_WORK, vote, file_enabled=True, office_enabled=True)["missing"]
    malformed = {"acceptance_conditions": [dict(OFFICE_WORK["acceptance_conditions"][0], input="An example")]}
    assert assess_admission(malformed, vote, file_enabled=True, office_enabled=True)["missing"] == [1]
    legacy = {"acceptance_conditions": [dict(OFFICE_WORK["acceptance_conditions"][0], file_io=False)]}
    assert not assess_admission(legacy, vote)["missing"]


def terminal(kernel, name, owner, payload, reply, *, step=None, authority=None, mission=MISSION):
    step = step or name
    kernel.add_step(mission, step, owner)
    kernel.bind(mission, name, owner, "hermes", owner)
    kernel.attach_native_binding(mission, name, authority=authority or f"{owner}.local", native_target=name)
    kernel.admit(mission, step, name, name, payload, reserve=1)
    kernel.claim(name)
    native = "native-" + name
    kernel.accept(name, native)
    response = json.dumps(reply)
    kernel.finish(name, native, "completed", result={"final_response": response})
    from private_mission_transport import identity

    with kernel.store.transaction(write=False) as db:
        original, = db.execute("SELECT payload FROM attempts WHERE id=?", (name,)).fetchone()
    receipt = dict(identity(dict(attempt=name, mission=mission, binding=name, payload=json.loads(original))),
                   native_id=native, hostname=authority or f"{owner}.local", source_sha256="fixture-worker",
                   status="completed", captures=[], mode="closed", max_turns=1, max_reads=0,
                   final_response=response, turns=[{"turn_id": native, "response": response}])
    archive = kernel.store.path.parent / "receipts"
    archive.mkdir(mode=0o700, exist_ok=True)
    (archive / (digest(name) + ".json")).write_text(json.dumps(receipt))


@pytest.fixture
def setup(tmp_path):
    kernel = Kernel(tmp_path / "mission.sqlite")
    gate = NativeReviewGate(kernel)
    ReleaseGate(kernel)
    kernel.bootstrap(MISSION, "local-file-case", ("author", "reviewer"), 20)
    terminal(kernel, "proposal", "author", {}, {
        "proposal": "Transform selected files", "criteria": "Actual hidden file outcomes differ",
        "sources": [SOURCE], "work_item": WORK,
    })
    packet = gate.freeze(MISSION, "proposal", {SOURCE: b"same evidence"})
    revision = packet["revision"]
    terminal(kernel, "review", "reviewer", {"review_packet": packet},
             {"revision": revision, "verdict": "PASS", "reason": "Supported independent file and DOM verification."})
    return kernel, gate, revision


def case_turn(kernel, revision, *, actor="reviewer", reply=RAW_CASES, authority=None):
    with kernel.store.transaction(write=False) as db:
        payload = files.case_request(db, MISSION, revision, "review")
    terminal(kernel, f"cases-{actor}", actor, payload, reply, step=files.case_step(revision), authority=authority)
    return f"cases-{actor}"


def test_file_revision_blocks_native_admission_without_prebuild_commitment(setup):
    kernel, gate, revision = setup
    files.enroll(kernel, MISSION, revision)
    with pytest.raises(sqlite3.IntegrityError, match="file acceptance"):
        gate.decide(MISSION, "review")
    attempt = case_turn(kernel, revision)
    sealed = files.seal(kernel, MISSION, revision, "review", attempt)
    decision = gate.decide(MISSION, "review")
    assert decision["verdict"] == "PASS"
    kernel.bind(MISSION, "build", "author", "reviewed-local", "author")
    request = gate.admit(MISSION, decision["decision_id"], binding="build", reserve=1)
    assert request.payload["work_item"] == WORK
    assert "once water" not in json.dumps(request.payload)
    assert "DEUX LIGNES" not in json.dumps([request.payload, sealed])
    assert files.seal(kernel, MISSION, revision, "review", attempt) == sealed


@pytest.mark.parametrize(("case_owner", "authority"), (("author", None), ("reviewer", "other.local")))
def test_different_native_actor_cannot_freeze_the_independent_reviewers_cases(setup, case_owner, authority):
    kernel, _, revision = setup
    files.enroll(kernel, MISSION, revision)
    attempt = case_turn(kernel, revision, actor=case_owner, authority=authority)
    with pytest.raises(ValueError, match="independent reviewer"):
        files.seal(kernel, MISSION, revision, "review", attempt)


def test_rejects_two_cases_with_canned_identical_oracle(setup):
    kernel, _, revision = setup
    files.enroll(kernel, MISSION, revision)
    first, second = RAW_CASES["file_cases"]
    attempt = case_turn(kernel, revision, reply={"file_cases": [first, dict(second, expected=first["expected"])]})
    with pytest.raises(ValueError, match="distinct"):
        files.seal(kernel, MISSION, revision, "review", attempt)


def test_cannot_enrol_a_revision_after_native_development_admission(setup):
    kernel, gate, revision = setup
    decision = gate.decide(MISSION, "review")
    kernel.bind(MISSION, "build", "author", "reviewed-local", "author")
    gate.admit(MISSION, decision["decision_id"], binding="build", reserve=1)
    with pytest.raises(ValueError, match="before development"):
        files.enroll(kernel, MISSION, revision)


@pytest.mark.parametrize(("changed", "reason"), [
    ({"input": "click"}, "author-visible"),
    ({"expected": "once water\n"}, "echo"),
])
def test_reviewers_cannot_count_advertised_or_echoed_case(setup, changed, reason):
    kernel, _, revision = setup
    files.enroll(kernel, MISSION, revision)
    first, second = RAW_CASES["file_cases"]
    attempt = case_turn(kernel, revision, reply={"file_cases": [dict(first, **changed), second]})
    with pytest.raises(ValueError, match=reason):
        files.seal(kernel, MISSION, revision, "review", attempt)


def test_file_condition_requires_native_case_and_cannot_use_a_dom_assertion():
    from private_acceptance_coverage import assess_admission, assess_release

    admitted = {"coverage": [{"condition": 1, "supported": True, "method": "Compare downloaded file bytes"}]}
    assert not assess_admission(WORK, admitted, literal_examples=True, file_enabled=True)["missing"]
    empty_output = {"acceptance_conditions": [dict(WORK["acceptance_conditions"][0], expected="")]}
    assert not assess_admission(empty_output, admitted, literal_examples=True, file_enabled=True)["missing"]
    proof = {"status": "passed", "cases": {
        "first": {"condition": 1, "receipt_sha256": "a" * 64},
    }}
    vote = {"coverage": [{"condition": 1, "assertion": "file:first", "reason": "Measured actual bytes."}]}
    assert not assess_release(WORK, vote, {}, file_qa=proof, file_enabled=True)["missing"]
    vote["coverage"][0]["assertion"] = "1.2"
    fake_dom = {"1.2": {"inputs": ["click"], "assertion": {"op": "assert_text", "contains": "Written"}}}
    assert assess_release(WORK, vote, fake_dom, file_qa=proof, file_enabled=True)["missing"] == [1]


@pytest.mark.platforms("macos")
@pytest.mark.parametrize("scenario", ("valid", "valid_office", "invalid_office", "office_archive_missing",
                                       "office_seal_missing", "echo", "missing", "storage_unavailable",
                                       "confirmed_failure", "unconfirmed_failure"))
def test_normal_project_releases_only_the_exact_held_out_file_bytes(tmp_path, monkeypatch, capsys, scenario):
    import sys
    import tempfile
    from contextlib import contextmanager
    from pathlib import Path

    from private_html_smoke import CHROME
    import private_browser_file_storage as storage
    import private_mission as mission
    from private_feishu_service import run_private
    from private_mission_portfolio import audit, bundle_check
    from private_mission_transport import identity
    from private_release_access import RecipientGrant, issue_access, verify_access
    from private_release_channel import Channel, make_key
    from test_private_group_evidence_preflight import StackQuestionStation
    from test_private_group_source_supplement import setup_routes

    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")

    prebuild_damage = scenario in {"office_archive_missing", "office_seal_missing"}
    office_case = prebuild_damage or scenario in {"valid_office", "invalid_office"}
    accepted_scenario = scenario in {"valid", "valid_office"}
    storage_entries = []

    @contextmanager
    def fixture_storage(parent):
        assert parent == tmp_path
        storage_entries.append(parent)
        if scenario == "storage_unavailable":
            raise ValueError("synthetic storage setup failure")
        # These controller tests use real Chrome, with the volume allocation tested separately.
        with tempfile.TemporaryDirectory(prefix="test-file-case-", dir=parent) as folder:
            yield Path(folder)

    monkeypatch.setattr(storage, "bounded_browser_storage", fixture_storage)

    def unexpected_browser(*_args, **_kwargs):
        raise AssertionError("file QA browser launched without writable storage or after cold approval")

    if scenario == "storage_unavailable":
        monkeypatch.setattr(files.browser, "verify_on_storage", unexpected_browser)
    transform = "text" if scenario == "echo" else "text.toUpperCase()"
    html = """<!doctype html><label>Upload text <input id="upload" type="file" accept="text/plain"></label>
        <button id="download">Write</button><output id="status"></output>
        <script>document.getElementById("download").onclick = async () => {
            document.getElementById("status").textContent = "Written";
            const file = document.getElementById("upload").files[0];
            if (!file) return;
            const text = await file.text();
            const link = document.createElement("a");
            link.href = URL.createObjectURL(new Blob([RESULT], {type: "text/plain"}));
            link.download = "result.txt"; document.body.append(link); link.click();
        };</script>""".replace("RESULT", transform)
    dom_steps = [{"op": "click", "selector": "#download"},
                 {"op": "assert_text", "selector": "#status", "contains": "Written"}]
    scope = "Convert the user's UTF-8 text file to uppercase, then download the result."
    request_quote = "I want to uppercase my own text files offline and save the new file."
    work = dict(WORK, scope=scope)
    challenge = {"file_condition": 1, "oracle": "Uppercase each letter and preserve the line breaks."}
    hidden = ("once water", "DEUX LIGNES", "opaque-a")
    case_vote = RAW_CASES
    if office_case:
        from test_private_office_controller_fixture import OFFICE_CONTROLLER_FIXTURE_HTML

        scope = "Convert the actual small DOCX document to ODT, preserving its ordered paragraphs and direct styles."
        request_quote = "I want a small DOCX converted offline to ODT with its text and direct styles preserved."
        work = dict(OFFICE_WORK, scope=scope)
        challenge = {"file_condition": 1, "oracle": "Compare ordered paragraphs and exact direct style flags in ODT."}
        hidden = ("Heldout Alpha", "Heldout β", "office-fixture-private-a")
        case_vote = {"file_cases": [
            {"case_id": label, "fixture_id": f"office-fixture-private-{ordinal}", "condition": 1,
             "input": office_projection(text), "expected": office_projection(text)}
            for (label, ordinal, text) in zip(("first", "second"), ("a", "b"), hidden[:2], strict=True)
        ]}
        if scenario == "invalid_office":
            case_vote["file_cases"][1]["expected"] = case_vote["file_cases"][0]["expected"]
        html = OFFICE_CONTROLLER_FIXTURE_HTML
        dom_steps[-1] = {**dom_steps[-1], "contains": "Select a DOCX"}
        assert all(text not in html for text in hidden)

    class FileRoute(StackQuestionStation):
        quote = request_quote

        def invoke(self, argv, **kwargs):
            if "-c" in argv:
                return super().invoke(argv, **kwargs)
            packet = json.loads(kwargs["input"])
            payload = packet["payload"]
            contract = payload["response_contract"]
            if "file_acceptance_revision" in payload:
                assert self.config["hostname"] == "mac"
                assert bool(payload.get("office_file_formats")) is office_case
                if scenario in {"confirmed_failure", "unconfirmed_failure"}:
                    return self.failed_case_receipt(packet)
                answer = {"hold_reason": "No independent fixture for once water"} if scenario == "missing" else case_vote
            elif contract.startswith(mission.DEVELOP):
                assert not prebuild_damage, "damaged Office custody entered development"
                assert self.config["hostname"] == "ubuntu"
                assert payload["approved_input"]["work_item"] == work
                assert all(text not in json.dumps(payload, ensure_ascii=False) for text in hidden)
                answer = {"filename": "index.html", "content": html, "announcement": "Local",
                          "release_notes": "Offline fixture only", "steps": dom_steps}
            elif "qa_candidate" in payload:
                assert payload["demand_challenge"]["challenge"] == challenge
                answer = {"reason": "Check the visible controls with a real interaction.",
                          "cases": [{"steps": dom_steps}]}
            elif contract == files.QA_PROMPT:
                assert self.config["hostname"] == "mac"
                assert all(text not in json.dumps(payload, ensure_ascii=False) for text in hidden[:2])
                answer = {"file_plans": [
                    {"case_id": row["case_id"], "fixture_id": row["fixture_id"],
                     "upload_selector": "#upload", "download_selector": "#download"}
                    for row in payload["private_file_cases"]
                ]}
            elif contract.startswith(mission.RELEASE):
                assert self.config["hostname"] == "mac"
                assert set(payload["independent_file_qa"]["cases"]) == {"first", "second"}
                assert payload["demand_challenge"]["challenge"] == challenge
                assert all(text not in json.dumps(payload, ensure_ascii=False) for text in hidden)
                answer = {"candidate_sha256": payload["release_candidate"], "verdict": "PASS", "reason": "Checked",
                          "coverage": [{"condition": 1, "assertion": "file:first", "reason": "Verified bytes."}],
                          "demand_assertion": "file:second", "demand_reason": "Observed exact uppercase file bytes."}
            else:
                if "children" in payload:
                    assert all(text not in json.dumps(payload, ensure_ascii=False) for text in hidden)
                raw = super().invoke(argv, **kwargs)
                receipt = json.loads(raw)
                answer = json.loads(receipt["final_response"])
                if "proposal" in answer:
                    answer.update(proposal=scope, work_item=work)
                elif "review_packet" in payload:
                    assert payload["prior_demand_findings"] == []
                    answer.update(coverage=[{"condition": 1, "supported": True,
                                             "method": "Compare actual downloaded bytes"}],
                                  demand_alignment={"request_quote": self.quote, "scope_quote": scope,
                                                    "requested_scope": "variable_inputs",
                                                    "work_scope": "variable_inputs", "challenge": challenge,
                                                    "rationale": "Transforms the user's own files offline.",
                                                    "prior_resolutions": []})
                else:
                    return raw
                receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(answer)
                return json.dumps(receipt).encode()
            key = "native-" + packet["attempt"]
            text = json.dumps(answer)
            receipt = dict(identity(packet), status="completed", hostname=self.config["hostname"],
                           source_sha256="fixed-worker", native_id=key, captures=[], usage={},
                           final_response=text, turns=[{"turn_id": key, "response": text}],
                           mode="closed", max_turns=1, max_reads=0)
            return json.dumps(receipt).encode()

        def failed_case_receipt(self, packet):
            native_id = "native-" + packet["attempt"]
            terminal = scenario == "confirmed_failure"
            exit_reason = "text_response(stop)" if terminal else "unspecified"
            turn = dict(turn_id=native_id, native_completed=terminal, native_exit_reason=exit_reason, response=None)
            receipt = dict(identity(packet), native_id=native_id, hostname=self.config["hostname"],
                           source_sha256=self.config["sha256"], status="failed", mode="closed", max_turns=1,
                           max_reads=0, captures=[], turns=[turn], native_completed=terminal,
                           native_exit_reason=exit_reason)
            if terminal:
                turn.update(response='{"file_cases":', format_error="invalid format")
                receipt.update(error="ValueError", detail="native response contract: invalid format",
                               provider_requests=[{"round": 1, "http_status": 200, "finish_reason": "stop"}])
            return json.dumps(receipt).encode()

    _, config = setup_routes(monkeypatch, "index")
    routes = {name: FileRoute(name, True) for name in ("mac", "ubuntu")}
    monkeypatch.setattr(mission, "Route", lambda spec: routes[spec["hostname"]])
    config.update(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
                  group_stack_question_identity_v1=True, group_review_quote_repair_v1=True,
                  group_review_evidence_handoff_v2=True, group_ledger_summary_v1=True,
                  private_acceptance_coverage_v1=True, group_demand_alignment_v1=True,
                  private_file_acceptance_v1=True, browser_python=sys.executable, slots=10,
                  peer_browser_revision_v1={"required_acceptance": ["Verify visible file controls"]},
                  nodes={name: route.config for name, route in routes.items()},
                  public_request_channels=[{"url": FileRoute.index}])
    if office_case:
        config["private_office_acceptance_v1"] = True
    if accepted_scenario:
        key = tmp_path / "staging.key"
        public = make_key(key)
        config["private_release_channel"] = {"directory": str(tmp_path / "staging"), "signing_key": str(key)}

    def deny_native_work():
        for route in routes.values():
            monkeypatch.setattr(route, "invoke", lambda *a, **kw: pytest.fail("cold file acceptance contacted a worker"))
            monkeypatch.setattr(route, "capture", lambda *a, **kw: pytest.fail("cold file acceptance fetched a source"))

    if prebuild_damage:
        original_seal = files.seal

        def restart_before_development(kernel, child, revision, admission, case):
            original_seal(kernel, child, revision, admission, case)
            with kernel.store.transaction() as db:
                if scenario == "office_archive_missing":
                    db.execute("DELETE FROM private_office_case_inputs WHERE revision=?", (revision,))
                else:
                    db.execute("DELETE FROM journal WHERE mission=? AND subject=? AND event='private_file_cases_sealed'",
                               (child, case))
            return original_seal(Kernel(kernel.store.path), child, revision, admission, case)

        monkeypatch.setattr(files, "seal", restart_before_development)
        error = "office fixture archive" if scenario == "office_archive_missing" else "prebuild journal seal"
        with pytest.raises(RuntimeError, match="project needs reconciliation"):
            run_private(tmp_path, config)
        failed, = json.loads((tmp_path / "observation.json").read_bytes())["projects"]
        assert failed["error"] == "ValueError" and error in failed["reason"]
        assert storage_entries == []
        with Kernel(tmp_path / "mission.sqlite").store.transaction(write=False) as db:
            assert db.execute("SELECT COUNT(*) FROM native_development_attempts").fetchone()[0] == 0
            assert db.execute("SELECT 1 FROM journal WHERE event=?", (files.BLOCKED_EVENT,)).fetchone() is None
        return
    if scenario == "unconfirmed_failure":
        with pytest.raises(RuntimeError, match="needs reconciliation"):
            run_private(tmp_path, config)
        assert audit(tmp_path) is None and storage_entries == []
        with Kernel(tmp_path / "mission.sqlite").store.transaction(write=False) as db:
            state, = db.execute("SELECT state FROM attempts WHERE step LIKE 'private-file-cases-%'").fetchone()
            assert state == "unknown"
            assert db.execute("SELECT COUNT(*) FROM native_development_attempts").fetchone()[0] == 0
            assert db.execute("SELECT 1 FROM journal WHERE event=?", (files.BLOCKED_EVENT,)).fetchone() is None
        return
    report = run_private(tmp_path, config)
    observation = json.loads((tmp_path / "observation.json").read_bytes())
    result, = observation["projects"]
    child, = audit(tmp_path)["children"]
    child_mission = result["mission"]
    assert child["child"] == child_mission
    assert child["release_pass"] is accepted_scenario
    kernel = Kernel(tmp_path / "mission.sqlite")
    console = capsys.readouterr()
    output = json.dumps([result, report]) + console.out + console.err
    assert all(text not in output for text in hidden)
    if scenario in {"missing", "confirmed_failure", "invalid_office"}:
        assert result["release_blocked"] == "private_file_cases_unverified" and result["development_starts"] == 0
        failure = result["file_case_failure"]
        assert child["file_case_failure"] == failure
        assert failure["reason"] == {
            "missing": "reviewer_declined", "confirmed_failure": "confirmed_native_failure",
            "invalid_office": "invalid_fixtures",
        }[scenario]
        assert storage_entries == []
        assert "未取得可核验的独立文件验收用例" in report["body"]
        with kernel.store.transaction(write=False) as db:
            assert db.execute("SELECT COUNT(*) FROM native_development_attempts").fetchone()[0] == 0
        deny_native_work()
        with monkeypatch.context() as cold:
            if scenario == "invalid_office":
                from zipfile import ZipFile
                cold.setattr(ZipFile, "writestr", unexpected_browser)
            assert run_private(tmp_path, config) == report
        receipt = tmp_path / "receipts" / (digest(failure["attempt"]) + ".json")
        original = receipt.read_bytes()
        receipt.write_text(json.dumps(dict(json.loads(original), usage_status="changed receipt")))
        with pytest.raises(ValueError, match="file case stop differs"):
            audit(tmp_path)
        receipt.write_bytes(original)
        assert audit(tmp_path)["children"] == [child]
        return
    assert result["development_starts"] == 1
    assert storage_entries == [tmp_path]
    if scenario == "storage_unavailable":
        assert result["release_blocked"] == "private_file_qa_unverified"
        assert "independent_file_qa" not in result
        assert "release_acceptance" not in result
        with kernel.store.transaction(write=False) as db:
            assert db.execute("SELECT COUNT(*) FROM release_acceptance").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM private_file_case_receipts").fetchone()[0] == 0
        return
    if scenario == "echo":
        assert result["release_blocked"] == "private_file_qa_unverified"
        assert "release_acceptance" not in result
        checksum = result["candidate"]["sha256"]
        terminal(kernel, "alternate-release", "mac", {"release_candidate": checksum},
                 {"candidate_sha256": checksum, "verdict": "PASS", "reason": "DOM said Written."},
                 mission=child_mission)
        with pytest.raises(sqlite3.IntegrityError, match="file acceptance"):
            ReleaseGate(kernel).accept(child_mission, checksum, "alternate-release")
        with kernel.store.transaction(write=False) as db:
            assert db.execute("SELECT COUNT(*) FROM release_acceptance").fetchone()[0] == 0
        return
    checksum = result["candidate"]["sha256"]
    assert result["release_acceptance"]["verdict"] == "PASS"
    assert result["release_coverage"]["missing"] == []
    assert result["independent_file_qa"] == result["release_coverage"]["file_evidence"]
    assert result["release_coverage"]["demand_alignment"]["assertion"] == "file:second"
    assert result["release_coverage"]["demand_alignment"]["verified"]
    staged, = observation["private_staging"]
    assert staged["package_sha256"] == checksum == result["independent_file_qa"]["candidate_sha256"]
    assert staged["public_key"] == public
    grant = RecipientGrant("independent-consumer", staged["product"], checksum, "a" * 64, 90, 110)
    channel = Channel(config["private_release_channel"])

    def access(nonce):
        return issue_access(channel, principal=grant.recipient, grant=grant, nonce=nonce, clock=lambda: 100)

    nonce = "a" * 64
    delivery = access(nonce)
    descriptor = verify_access(public, delivery, recipient=grant.recipient, product=grant.product,
                               package_sha256=checksum, nonce=nonce, now=101)
    assert descriptor["package_sha256"] == checksum
    assert descriptor["acceptance"] == {"qa_mission": child_mission,
                                       "qa_receipt_sha256": digest(result["release_acceptance"])}
    assert all(text not in json.dumps(delivery.receipt, ensure_ascii=False) for text in hidden)
    with kernel.store.transaction(write=False) as db:
        usage = db.execute("""SELECT m.budget,SUM(a.reserve) FROM missions m JOIN attempts a ON a.mission=m.id
                              GROUP BY m.id""").fetchall()
        assert usage and all(budget == 10 and used <= budget for budget, used in usage)
        assert bundle_check(tmp_path, db, child_mission, result, require_peer=True, require_coverage=True)

    monkeypatch.setattr(files.browser, "verify_file_case", unexpected_browser)
    monkeypatch.setattr(files.browser, "verify_on_storage", unexpected_browser)
    monkeypatch.setattr(storage, "bounded_browser_storage", unexpected_browser)
    original_pins = files._pins

    def changed_browser_drivers(paths=files.SOURCE_PATHS):
        if paths is files.SOURCE_PATHS:
            return {"source_sha256": "3" * 64, "base_driver_sha256": "4" * 64, "storage_driver_sha256": "5" * 64}
        return original_pins(paths)

    monkeypatch.setattr(files, "_pins", changed_browser_drivers)
    deny_native_work()
    if office_case:
        from hashlib import sha256
        from zipfile import ZipFile
        import private_office_acceptance as office_acceptance
        changed = tmp_path / "changed-office-tool.py"
        changed.write_text("raise AssertionError('cold replay used the installed office tool')\n")
        with monkeypatch.context() as newer_toolchain:
            newer_toolchain.setattr(office_acceptance, "DRIVER_PATHS", {
                key: changed for key in office_acceptance.DRIVER_PATHS
            })
            newer_toolchain.setattr(files.browser.office, "__file__", str(changed))
            newer_toolchain.setattr(files.browser.office, "inspect", unexpected_browser)
            newer_toolchain.setattr(ZipFile, "writestr", unexpected_browser)
            assert run_private(tmp_path, config) == report
            assert access(nonce) == delivery
        with kernel.store.transaction() as db:
            revision, = db.execute("SELECT revision FROM release_candidates WHERE sha256=?", (checksum,)).fetchone()
            archived_inputs = db.execute("SELECT case_id,sha256,bytes FROM private_office_case_inputs "
                                         "WHERE revision=? ORDER BY case_id", (revision,)).fetchall()
            assert len(archived_inputs) == 2
            stored_case, stored_pin, stored_bytes = archived_inputs[0]
            assert 0 < len(stored_bytes) <= 4096 and sha256(stored_bytes).hexdigest() == stored_pin
            db.execute("UPDATE private_office_case_inputs SET bytes=? WHERE revision=? AND case_id=?",
                       (b"X" + stored_bytes[1:], revision, stored_case))
        with kernel.store.transaction(write=False) as db, pytest.raises(ValueError, match="office fixture archive"):
            bundle_check(tmp_path, db, child_mission, result, require_peer=True, require_coverage=True)
        with kernel.store.transaction() as db:
            db.execute("DELETE FROM private_office_case_inputs WHERE revision=? AND case_id=?", (revision, stored_case))
        with kernel.store.transaction(write=False) as db, pytest.raises(ValueError, match="office fixture archive"):
            bundle_check(tmp_path, db, child_mission, result, require_peer=True, require_coverage=True)
        with kernel.store.transaction() as db:
            db.execute("INSERT INTO private_office_case_inputs VALUES (?,?,?,?)",
                       (revision, stored_case, stored_pin, stored_bytes))
    assert run_private(tmp_path, config) == report
    with kernel.store.transaction(write=False) as db:
        driver, = db.execute("SELECT details FROM journal WHERE event=?", (files.DRIVER_EVENT,)).fetchone()
    expected_drivers = {"source_sha256", "base_driver_sha256", "storage_driver_sha256"}
    if office_case:
        expected_drivers.update(("office_parser_sha256", "office_fixture_sha256"))
    for pin in expected_drivers:
        archived = tmp_path / "browser-drivers" / (json.loads(driver)[pin] + ".py")
        original = archived.read_bytes()
        archived.write_bytes(original + b"# changed")
        with kernel.store.transaction(write=False) as db, pytest.raises(ValueError, match="(?:driver|office tool) archive"):
            bundle_check(tmp_path, db, child_mission, result, require_peer=True, require_coverage=True)
        archived.write_bytes(original)
    for step_prefix in ("private-file-cases-", "private-file-qa-"):
        with kernel.store.transaction(write=False) as db:
            attempt, = db.execute("SELECT id FROM attempts WHERE step LIKE ?", (step_prefix + "%",)).fetchone()
        path = tmp_path / "receipts" / (digest(attempt) + ".json")
        original = path.read_bytes()
        changed = json.loads(original)
        changed["provider_requests"] = [{"provider_response_id": "different native response digest"}]
        path.write_text(json.dumps(changed))
        with kernel.store.transaction(write=False) as db, pytest.raises(ValueError, match="native.*receipt|prebuild seal"):
            bundle_check(tmp_path, db, child_mission, result, require_peer=True, require_coverage=True)
        path.write_bytes(original)
    with kernel.store.transaction() as db:
        observed, = db.execute("SELECT output FROM private_file_case_receipts WHERE candidate=? AND case_id='first'",
                               (checksum,)).fetchone()
        db.execute("UPDATE private_file_case_receipts SET output=? WHERE candidate=? AND case_id='first'",
                   (b"tampered expected byte custody", checksum))
    error = "ZIP container" if office_case else "output bytes"
    with kernel.store.transaction(write=False) as db, pytest.raises(ValueError, match=error):
        bundle_check(tmp_path, db, child_mission, result, require_peer=True, require_coverage=True)
    with pytest.raises(ValueError, match=error):
        access(nonce)
    with kernel.store.transaction() as db:
        db.execute("UPDATE private_file_case_receipts SET output=? WHERE candidate=? AND case_id='first'",
                   (observed, checksum))
    with kernel.store.transaction(write=False) as db:
        assert bundle_check(tmp_path, db, child_mission, result, require_peer=True, require_coverage=True)
    assert access(nonce) == delivery
    channel.rollback(checksum, withdraw=True)
    with pytest.raises(ValueError, match="active"):
        access("b" * 64)
