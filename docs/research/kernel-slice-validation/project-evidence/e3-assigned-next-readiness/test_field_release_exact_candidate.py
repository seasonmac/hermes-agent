"""Exercise the original signed release and excerpt observer with a local synthetic provider."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest


RELEASE = "4f21b4e69f41bff64eb81ef56cdfb1075188c7cbad98860f15cec3e19eeb7c99"
HTML = """<!doctype html><label>Upload <input id="upload" type="file"></label>
<button id="download">Write</button><output id="status"></output>
<script>document.querySelector('#download').onclick = async () => {
  document.querySelector('#status').textContent = 'Written';
  const input = document.querySelector('#upload').files[0];
  if (!input) return;
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([(await input.text()).toUpperCase()], {type: 'text/plain'}));
  link.download = 'result.txt'; document.body.append(link); link.click();
};</script>"""
STEPS = [{"op": "click", "selector": "#download"},
         {"op": "assert_text", "selector": "#status", "contains": "Written"}]
SCOPE = "Convert the user's UTF-8 text file to uppercase, then download the result."
CHALLENGE = {"file_condition": 1, "oracle": "Uppercase each letter and preserve the line breaks."}


@pytest.fixture
def frozen_candidate(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    kit = root / "reproducibility"
    runpy.run_path(str(kit / "rebuild.py"))["build"](SimpleNamespace(
        source=kit / "releases" / RELEASE[:8], output=tmp_path, release=RELEASE,
    ))
    bundle = tmp_path / RELEASE
    monkeypatch.syspath_prepend(str(root / "integration"))  # Only shared test fixtures resolve here.
    monkeypatch.syspath_prepend(str(bundle))
    return bundle


@pytest.fixture
def local_stations(frozen_candidate, tmp_path, monkeypatch):
    from collab_runtime.store import digest
    import native_mission_worker as worker
    import private_file_acceptance as files
    import private_mission as mission
    from private_mission_transport import Route, identity
    from test_native_worker_rendered_excerpt import http_response
    from test_private_file_acceptance import RAW_CASES, WORK
    from test_private_group_evidence_preflight import StackQuestionStation
    from test_private_group_source_supplement import setup_routes

    work = dict(WORK, scope=SCOPE)
    rendered = {}

    class Station(StackQuestionStation):
        quote = "I want to uppercase my own text files offline and save the new file."

        def __init__(self, node, mode):
            super().__init__(node, True)
            self.mode = mode
            script = frozen_candidate / ("native_mission_worker.py" if mode == "public_research"
                                         else "native_generation_worker.py")
            state = tmp_path / (node + "-" + mode)
            state.mkdir(mode=0o700)
            self.config.update(python=sys.executable, worker=str(script), repo=str(frozen_candidate),
                               state=str(state), sha256=sha256(script.read_bytes()).hexdigest())

        def capture(self, packet, source):
            if "path" not in source:  # StackQuestionStation building the synthetic HTTP response.
                return super().capture(packet, source)
            return Route.capture(self, packet, source)

        def reply(self, packet, argv, kwargs):
            payload = packet["payload"]
            contract = payload["response_contract"]
            if "file_acceptance_revision" in payload:
                assert self.config["hostname"] == "mac"
                return RAW_CASES
            if contract.startswith(mission.DEVELOP):
                assert self.config["hostname"] == "ubuntu"
                assert payload["approved_input"]["work_item"] == work
                assert all(row["input"].strip() not in json.dumps(payload, ensure_ascii=False)
                           for row in RAW_CASES["file_cases"])
                return dict(filename="index.html", content=HTML, announcement="Local", release_notes="Fixture", steps=STEPS)
            if "qa_candidate" in payload:
                return {"reason": "Exercise the file control.", "cases": [{"steps": STEPS}]}
            if contract == files.QA_PROMPT:
                return {"file_plans": [dict(case_id=row["case_id"], fixture_id=row["fixture_id"],
                                            upload_selector="#upload", download_selector="#download")
                                       for row in payload["private_file_cases"]]}
            if contract.startswith(mission.RELEASE):
                return dict(candidate_sha256=payload["release_candidate"], verdict="PASS", reason="Checked",
                            coverage=[dict(condition=1, assertion="file:first", reason="Observed bytes.")],
                            demand_assertion="file:second", demand_reason="Observed exact uppercase file bytes.")
            receipt = json.loads(super().invoke(argv, **kwargs))
            answer = json.loads(receipt["final_response"])
            if "proposal" in answer:
                answer.update(proposal=SCOPE, work_item=work)
            if "review_packet" in payload:
                answer.update(coverage=[dict(condition=1, supported=True, method="Compare downloaded bytes")],
                              demand_alignment=dict(request_quote=self.quote, scope_quote=SCOPE,
                                                    requested_scope="variable_inputs", work_scope="variable_inputs",
                                                    challenge=CHALLENGE, rationale="Transforms the user's own files offline.",
                                                    prior_resolutions=[]))
            return answer, receipt["captures"]

        def invoke(self, argv, **kwargs):
            if "-c" in argv:
                return Route.invoke(self, argv, **kwargs)
            packet = json.loads(kwargs["input"])
            folder = Path(self.config["state"]) / digest([packet["mission"], packet["attempt"]])
            if "--query-only" in argv:
                return (folder / "progress.json").read_bytes()
            folder.mkdir(mode=0o700)
            worker.store(folder / "packet.json", packet)
            result = self.reply(packet, argv, kwargs)
            answer, sources = result if isinstance(result, tuple) else (result, [])
            response = json.dumps(answer, ensure_ascii=False)
            turn = "native-" + packet["attempt"]
            limits = worker.RoundLimits(packet["payload"].get("worker_limits", {}), self.mode == "closed",
                                        numbered_indexes=packet["payload"].get("numbered_index_urls"))
            snapshot = dict(identity(packet), status="completed", hostname=self.config["hostname"],
                            source_sha256=self.config["sha256"], mode=self.mode,
                            fingerprint=digest([packet, self.mode]), native_id=turn, receipt_replay=False,
                            captures=[], final_response=response, usage=None, usage_status="unknown", turns=[],
                            max_turns=limits.turns, max_reads=limits.reads)
            if sources:
                assert self.mode == "public_research"
                urls = [row["url"] for row in sources]
                action = (dict(action="read_index", ids=[limits.numbered_indexes.index(url) + 1 for url in urls])
                          if all(url in limits.numbered_indexes for url in urls) else dict(action="read_public", urls=urls))
                read = worker.canonical(action)
                assert limits.classify(read, 0, snapshot["captures"]) == urls
                snapshot["turns"].append(dict(turn_id=turn + "-read", response=read))
                (folder / "captures").mkdir(mode=0o700)
                self.archive_source(packet, folder, snapshot, urls, action["action"], limits)
            assert limits.classify(response, len(snapshot["turns"]), snapshot["captures"]) is None
            snapshot["turns"].append(dict(turn_id=turn, response=response))
            worker.store(folder / "progress.json", snapshot)
            return (folder / "progress.json").read_bytes()

        def archive_source(self, packet, folder, snapshot, urls, action, limits):
            endpoint = "https://api.stackexchange.com"
            station = self

            class HTTPS:
                def __init__(self, host, **_kwargs):
                    assert host == "api.stackexchange.com"

                def request(self, method, path, **_kwargs):
                    assert method == "GET" and endpoint + path in urls
                    self.body = station.capture(packet, {"url": endpoint + path})

                def getresponse(self):
                    return http_response(200, self.body, "application/json; charset=utf-8")

                def close(self):
                    pass

            with monkeypatch.context() as local_http:
                local_http.setattr(worker.socket, "getaddrinfo", lambda *_: [(2, 1, 6, "", ("93.184.216.34", 443))])
                local_http.setattr(worker.http.client, "HTTPSConnection", HTTPS)
                pages = worker.capture_sources(urls, action, folder, snapshot, limits=limits)
            for page, capture in zip(pages, snapshot["captures"], strict=True):
                rendered[self.config["hostname"], capture["rendered_excerpt"]["sha256"]] = page["text"].encode()

    _, config = setup_routes(monkeypatch, "index")
    stations = [Station(node, mode) for node in ("mac", "ubuntu") for mode in ("public_research", "closed")]
    public = {station.config["hostname"]: station.config for station in stations if station.mode == "public_research"}
    closed = {station.config["hostname"]: station.config for station in stations if station.mode == "closed"}
    monkeypatch.setattr(mission, "Route", lambda spec: next(station for station in stations if station.config == spec))
    config.update(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
                  group_stack_question_identity_v1=True, group_review_quote_repair_v1=True,
                  group_review_evidence_handoff_v2=True, group_ledger_summary_v1=True,
                  private_acceptance_coverage_v1=True, group_demand_alignment_v1=True,
                  private_file_acceptance_v1=True, browser_python=sys.executable, slots=10,
                  peer_browser_revision_v1={"required_acceptance": ["Verify visible file controls"]},
                  nodes=public, closed_nodes=closed, public_request_channels=[{"url": Station.index}])
    return config, {name: Route(spec) for name, spec in public.items()}, rendered


@pytest.mark.platforms("macos")
def test_frozen_candidate_release_scores_original_local_worker_excerpt(
    frozen_candidate, local_stations, tmp_path, monkeypatch,
):
    import field_review
    import private_browser_file_storage as storage
    from private_feishu_service import run_private
    from private_html_smoke import CHROME
    from private_release_channel import make_key
    from test_field_review import _bounds

    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")
    assert Path(sys.modules[run_private.__module__].__file__).parent == frozen_candidate
    assert Path(sys.modules["native_mission_worker"].__file__).parent == frozen_candidate
    config, routes, rendered = local_stations
    state = tmp_path / "field-original"
    state.mkdir(mode=0o700)
    key = tmp_path / "staging.key"
    trusted_key = make_key(key)
    config["private_release_channel"] = {"directory": str(state / "staging"), "signing_key": str(key)}

    @contextmanager
    def fixture_storage(parent):
        # Chrome uses native file IO; the hard-volume allocation is tested independently.
        with TemporaryDirectory(prefix="file-case-", dir=parent) as folder:
            yield Path(folder)

    monkeypatch.setattr(storage, "bounded_browser_storage", fixture_storage)
    run_private(state, config)
    with closing(sqlite3.connect(state / "staging" / "channel.sqlite")) as db:
        package, envelope = db.execute("SELECT pin,envelope FROM releases").fetchone()
    custody = _bounds(tmp_path, state, package, trusted_key, json.loads(envelope))
    result = field_review.review_field_release(**dict(custody, authorized_routes=routes))
    assert result["verified"] is True and result["proof_mode"] == "native_file"
    assert (result["developer"], result["reviewer"], result["package_sha256"]) == ("ubuntu", "mac", package)
    annex = tuple(custody["excerpt_directory"].iterdir())
    assert annex and all(stat.S_IMODE(file.stat().st_mode) == 0o400 for file in annex)
    observed = {file.name: file.read_bytes() for file in annex}
    assert any(node == "mac" and pin not in observed for node, pin in rendered)
    assert observed and observed == {pin: raw for (node, pin), raw in rendered.items() if node == "ubuntu"}
