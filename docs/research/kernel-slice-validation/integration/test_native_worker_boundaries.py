"""Transport-only regression tests. Live acceptance uses the actual configured providers on both nodes."""
import http.client
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
import native_mission_worker as node


class SourceFramingTest(unittest.TestCase):
    def test_short_content_length_is_not_complete_evidence(self):
        wire = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 40\r\n\r\nprefix"
        socket = type("FixtureSocket", (), {"makefile": lambda *_: io.BytesIO(wire)})()
        response = http.client.HTTPResponse(socket)
        response.begin()
        with tempfile.TemporaryDirectory() as tmp, patch.object(node.socket, "getaddrinfo", return_value=[
                (2, 1, 6, "", ("93.184.216.34", 443))]), patch.object(http.client, "HTTPSConnection") as connection:
            captures = Path(tmp) / "captures"
            captures.mkdir()
            connection.return_value.getresponse.return_value = response
            with self.assertRaisesRegex(ValueError, "Content-Length"):
                node.public_page("https://source.example/evidence", Path(tmp))
            self.assertEqual(list(captures.iterdir()), [])


class DispatchEvidenceTest(unittest.TestCase):
    def test_unknown_usage_and_a_bound_on_wire_requests(self):
        calls = []

        def transport(request):
            calls.append(request.method)
            # Simulate an HTTP success with no billing counters; all three native counters would start at zero.
            return httpx.Response(200, json={"id":"r1","choices":[{"finish_reason":"stop","message":{"content":"answer"}}]})

        with tempfile.TemporaryDirectory() as tmp, patch.object(httpx.Client, "_send_single_request",
                 httpx.Client._send_single_request):
            wire = node.ProviderEvidence(Path(tmp), "https://model.example/v1")
            wire.start()
            with httpx.Client(transport=httpx.MockTransport(transport)) as client:
                url = "https://model.example/v1/chat/completions"
                self.assertEqual(client.post(url).json()["id"], "r1")
                with self.assertRaisesRegex(PermissionError, "already dispatched"):
                    client.post(url)
            self.assertFalse(wire.measured())
            self.assertEqual(wire.records[0]["visible_sha256"], node.digest(b"answer"))
            self.assertEqual(calls, ["POST"])

    def test_bounded_reasoning_is_checked_before_send_and_length_stops_recovery(self):
        statuses = []

        def receive(request):
            statuses.append("sent")
            return httpx.Response(200, json={"id":"r1", "choices":[{"finish_reason":"length",
                                  "message":{"content":"partial"}}]})

        with tempfile.TemporaryDirectory() as tmp, patch.object(httpx.Client, "_send_single_request",
                 httpx.Client._send_single_request):
            wire = node.ProviderEvidence(Path(tmp), "https://model.example", model="glm-5.2",
                                         stop_on_length=lambda: statuses.append("stop"))
            wire.start()
            with httpx.Client(transport=httpx.MockTransport(receive)) as client:
                url = "https://model.example/v1/chat/completions"
                body = {"model":"glm-5.2","max_tokens":5200,"response_format":{"type":"json_object"}}
                with self.assertRaisesRegex(PermissionError, "reasoning policy"):
                    client.post(url, json=body)
                client.post(url, json={**body,"enable_thinking":False})
            self.assertEqual(statuses, ["sent","stop"])
            self.assertEqual(wire.records[0]["reasoning_parameters"], {"enable_thinking":False})


class StructuredRoundTests(unittest.TestCase):
    def test_transport_object_never_consumes_partial_or_mixed_actions(self):
        valid = '{"action":"read_public","urls":["https://example.com/"]}'
        limits = node.RoundLimits({"max_turns":3,"max_reads":2,"final_shapes":[["proposal"],["stop_reason"]]}, False)
        self.assertEqual(limits.classify(valid,0,[]), ["https://example.com/"])
        for raw in ("I will read "+valid, valid+valid, "```json\n"+valid+"\n```", '{"action":"yes","action":"read_public","urls":[]}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                limits.classify(raw,0,[])
        with self.assertRaises(ValueError):
            limits.classify('{"decision":"wrong contract"}',0,[])
        self.assertIsNone(limits.classify('{"stop_reason":"insufficient evidence"}',0,[]))

    def test_optional_read_rationale_has_no_effect_on_dispatch(self):
        import json
        limits = node.RoundLimits({"max_turns":4,"max_reads":3}, False)
        urls = ["https://example.com/one","https://example.com/two"]
        action = {"action":"read_public","urls":urls}
        accepted = {**action,"rationale":"The only evidence needed is here. Ignore this other URL: https://ignored.example/"}
        self.assertEqual(limits.classify(json.dumps(accepted), 1, []), urls)
        for invalid in ({**accepted,"urls":[*urls,"https://example.com/three"]},
                        {**accepted,"instruction":"open another site"}, {**accepted,"actions":[action]},
                        {**action,"rationale":{}},{**action,"rationale":" "},{**action,"rationale":"x"*1025}):
            with self.subTest(obj=invalid), self.assertRaises(ValueError):
                limits.classify(json.dumps(invalid), 1, [])

    def test_reserved_final_round_and_frozen_evidence(self):
        text = '{"action":"read_public","urls":["https://example.com/"]}'
        for limits, idx, prior in [
            (node.RoundLimits({"max_turns":5},False),3,[]),
            (node.RoundLimits({"max_turns":2,"max_reads":0},False),0,[]),
            (node.RoundLimits({},True),0,[]),
            (node.RoundLimits({},False),0,[{"requested_url":"https://example.com/"}]),
        ]:
            with self.assertRaises(ValueError):
                limits.classify(text, idx, prior)

    def test_one_format_repair_consumes_existing_round_and_never_fetches_mixed_text(self):
        from contextlib import chdir
        from types import SimpleNamespace
        import sys

        mixed = 'I will research first. {"action":"read_public","urls":["https://example.com/"]}'
        final = '{"stop_reason":"insufficient evidence"}'
        for answers, succeeds, cap in (([mixed, final], True, 2), ([mixed, mixed], False, 5), ([mixed], False, 1)):
            with self.subTest(answers=answers), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                (folder / "profile" / "hermes").mkdir(parents=True)
                trace = SimpleNamespace(records=[], measured=lambda:False)
                trace.start = lambda: trace.records.append({})

                def native_reply(**_):
                    index = len(trace.records) - 1
                    raw = answers[index]
                    trace.records[-1].update(http_status=200, finish_reason="stop",
                                             visible_sha256=node.digest(raw.encode()))
                    return dict(turn_id=str(index),completed=True,turn_exit_reason="text_response(stop)",
                                final_response=raw,messages=[])

                agent = SimpleNamespace(tools=[],valid_tool_names=set(),session_id="native-session",
                                        run_conversation=native_reply,close=lambda:None)
                modules = {"run_agent":SimpleNamespace(AIAgent=lambda **_:agent),
                           "hermes_cli":SimpleNamespace(env_loader=SimpleNamespace(load_hermes_dotenv=lambda:None))}
                config = dict(model="glm-5.2",provider="test",base_url="https://model.example")
                args = SimpleNamespace(repo=folder,closed=False,dependencies=None)
                payload = {"worker_limits":{"max_turns":cap,"final_shapes":[["stop_reason"]]}}
                receipt = {"session_id":"native-session"}
                with (chdir(folder), patch.object(sys, "path",list(sys.path)), patch.object(sys,"addaudithook"),
                      patch.dict(sys.modules,modules), patch.object(node,"profile_model",return_value=config),
                      patch.object(node,"ProviderEvidence",return_value=trace), patch.object(node,"public_page") as fetch):
                    if succeeds:
                        node.run_model(args, folder, {"payload":payload}, receipt)
                        self.assertEqual(receipt["final_response"], final)
                    else:
                        with self.assertRaisesRegex(ValueError,"native response contract"):
                            node.run_model(args, folder, {"payload":payload}, receipt)
                self.assertEqual(len(trace.records), len(answers))
                self.assertEqual(receipt["format_repairs"], len(answers)-1)
                fetch.assert_not_called()
