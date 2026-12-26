"""Verify O2 skill activation and withdrawal in a disposable local Hermes Gateway."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from hmac import compare_digest
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

from offline_experiment import bundle_record, content_hash


REPO = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parent / "kernel-slice-validation/integration"
OLD_INPUT = "O2 fixture: drop accepted receipt"
NEW_INPUT = "O2 fixture: baseline after withdrawal"
FOLLOWUP_INPUT = "O2 fixture: old session after withdrawal"
FIXTURE_KEY = "synthetic-o2-private-profile-only"


@dataclass(frozen=True)
class Skill:
    name: str
    version: str
    bundle_sha256: str
    check_basis: bool
    min_sources: int

    @classmethod
    def from_bundle(cls, role, version, frozen):
        bundle = bundle_record({name: frozen[name] for name in ("name", "check_basis", "min_sources")})
        assert bundle == frozen, "rendering input must match the frozen bundle"
        return cls(f"o2-{role}-{bundle['sha256'][:12]}", version, bundle["sha256"],
                   bundle["check_basis"], bundle["min_sources"])

    def render(self):
        basis = "Compare only rows with the same accounting basis." if self.check_basis else "Compare the provided rows."
        return (f"---\nname: {self.name}\ndescription: Check synthetic comparison inputs.\n"
                f"version: {self.version}\n---\n\n"
                f"# O2 local activation fixture\n\n{basis}\nRequire {self.min_sources} source(s).\n\n"
                f"Frozen bundle SHA-256: {self.bundle_sha256}\n").encode("utf-8")

    def pin(self, raw_sha256):
        return {"name": self.name, "version": self.version, "bundle_sha256": self.bundle_sha256,
                "raw_sha256": raw_sha256}


def _prepare_receiver(root, runtime, env):
    """Run the existing synthetic authority and retain its independently committed receiver input."""
    work = root / "evolution"
    source = json.loads((HERE / "fixture/holdout.json").read_bytes())["receiver"]
    for case in source:
        case["id"] = "native-probe-" + case["id"]
        for row in case["rows"]:
            row["source"] = "native-probe-" + row["source"]
            row["value"] += 100
    source_bytes = json.dumps(source).encode()
    holdout = root / "synthetic-held-out.json"
    holdout.write_bytes(source_bytes)

    def decision(action, *args):
        reply = subprocess.run(
            [sys.executable, "-B", str(HERE / "kernel_evolution.py"), action,
             "--runtime", str(runtime), "--work", str(work), *args],
            capture_output=True, text=True, env=env, timeout=20,
        )
        assert reply.returncode == 0, reply.stderr
        return json.loads(reply.stdout)

    staged = decision("stage", "--receiver-holdout-sha256", sha256(source_bytes).hexdigest())
    decision("decide", "--principal", "operator", "--expect-artifact-sha256", staged["artifact_sha256"])
    evaluation = decision("receiver-evaluate", "--holdout", str(holdout))
    assert evaluation["receiver_evaluation"]["verdict"] == "eligible"
    pin = evaluation["receiver_evaluation"]["artifact_sha256"]
    return work, decision, pin, json.loads((work / "frozen.json").read_bytes())


def _seal(vault, skill):
    sealed = vault / (skill.name + ".md")
    raw = skill.render()
    with sealed.open("xb") as file:
        file.write(raw)
    sealed.chmod(0o400)
    return sealed, sha256(raw).hexdigest()


def _install(home, skill, sealed, pin):
    """Expose exactly the pre-adoption bytes in the disposable profile."""
    raw = sealed.read_bytes()
    assert sha256(raw).hexdigest() == pin
    installed = home / "skills" / skill.name / "SKILL.md"
    installed.parent.mkdir(mode=0o700, parents=True)
    with installed.open("xb") as file:
        file.write(raw)
    installed.chmod(0o400)
    return installed


def _capture_wire(model):
    """Keep exact POST body bytes at the loopback peer before its normal fixture parser."""
    original = model.RequestHandlerClass
    model.wire = []
    model.metadata_probes = 0
    model.unexpected_posts = []
    model.wrong_profile_auth = 0

    class WireCapture(original):
        def do_POST(self):
            stream = self.rfile
            raw = stream.read(int(self.headers["Content-Length"]))
            if self.path == "/api/show":
                self.server.metadata_probes += 1
                self.send_error(404)
                return
            if self.path != "/v1/chat/completions":
                self.server.unexpected_posts.append(self.path)
                self.send_error(404)
                return
            if not compare_digest(self.headers.get("Authorization", ""), "Bearer " + FIXTURE_KEY):
                self.server.wrong_profile_auth += 1
                self.send_error(401)
                return
            self.server.wire.append(raw)
            try:
                self.rfile = BytesIO(raw)
                super().do_POST()
            finally:
                self.rfile = stream

    model.RequestHandlerClass = WireCapture


def _bind(work, slot, requested, text, create_id, skills):
    from collab_runtime.kernel import Kernel
    import kernel_evolution
    import receiver_evolution

    source_kernel = Kernel(work / kernel_evolution.DATABASE)
    evaluation = kernel_evolution.evaluation_record(source_kernel, work)
    source = kernel_evolution.audit(source_kernel, evaluation)
    options = SimpleNamespace(work=work, slot=slot, bundle=requested, action="receiver-bind")
    return receiver_evolution.dispatch(options, Kernel, evaluation[0], source, work / kernel_evolution.FROZEN,
                                       native_input={"text": text, "create_id": create_id, "skills": skills, "reserve": 20})


def _policy(home, sid):
    from hermes_state_local import POLICY_PREFIX

    with closing(sqlite3.connect((home / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
        return json.loads(db.execute("SELECT value FROM state_meta WHERE key=?", (POLICY_PREFIX + sid,)).fetchone()[0])


def _stable_prompt(home, sid):
    with closing(sqlite3.connect((home / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("""SELECT COALESCE(sp.prompt, s.system_prompt) FROM sessions s
                           LEFT JOIN system_prompts sp ON sp.hash=s.system_prompt_hash
                           WHERE s.id=?""", (sid,)).fetchone()[0]


def _observe(home, session, admission, terminal, raw_request, marker, skill, sealed, pin, binding):
    from gateway.session_policy import restore_policy
    from gateway.session_policy_credentials import policy_identity

    frozen = _policy(home, session)
    policy = restore_policy(frozen["policy"])
    assert frozen["session_id"] == session and json.loads(policy.request_json)["skills"] == [skill.name]
    assert binding.payload["native_skill"] == skill.pin(pin)
    assert sha256(sealed.read_bytes()).hexdigest() == pin
    expected = sealed.read_text(encoding="utf-8").strip()
    skill_prompt = policy.skills_prompt
    assert skill_prompt.count(expected) == 1 and skill_prompt.count("# O2 local activation fixture") == 1
    wire = json.loads(raw_request)
    assert wire["model"] == policy.model and not policy.toolsets
    assert not ({"tools", "tool_choice", "functions", "function_call"} & wire.keys())
    assert not any({"tool_calls", "function_call"} & message.keys() for message in wire["messages"])
    assert [m["content"] for m in wire["messages"] if m["role"] == "user"][-1] == marker
    [system] = [m["content"] for m in wire["messages"] if m["role"] == "system"]
    assert system.endswith("\n\n" + skill_prompt) and system.count(expected) == 1
    stable = system.removesuffix("\n\n" + skill_prompt)
    assert stable and stable == _stable_prompt(home, session), "the ordinary system prefix must match native storage"
    return {
        "bundle_sha256": skill.bundle_sha256,
        "version": skill.version,
        "policy_fields": {"check_basis": skill.check_basis, "min_sources": skill.min_sources},
        "logical_input_sha256": binding.payload_hash,
        "skill_sha256": pin,
        "native_session_sha256": sha256(session.encode()).hexdigest(),
        "native_admission_sha256": sha256(admission.encode()).hexdigest(),
        "native_policy_sha256": policy_identity(policy),
        "native_terminal_sha256": content_hash(terminal),
        "rendered_sha256": sha256(skill_prompt.encode()).hexdigest(),
        "stable_prompt_sha256": sha256(stable.encode()).hexdigest(),
        "wire_request_sha256": sha256(raw_request).hexdigest(),
        "tool_count": len(wire.get("tools") or ()),
    }


def _scenario(root, home, env, model, *, runtime):
    from collab_runtime.kernel import Kernel
    from collab_runtime.native import _terminal_usage
    from gateway.owner_identity import host_owner_subject
    from hermes_kernel import connect, rpc
    from receiver_evolution import DATABASE, MISSION
    from tests.gateway.fixtures.local_recovery_probe import daemon
    from tests.waiting import wait_until

    env.pop("OPENAI_API_KEY")
    dotenv = home / ".env"
    with os.fdopen(os.open(dotenv, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(f"OPENAI_API_KEY={FIXTURE_KEY}\n")
    work, decision, pin, plan = _prepare_receiver(root, runtime, env)
    receiver = Kernel(work / DATABASE)
    principal = host_owner_subject()
    candidate = Skill.from_bundle("candidate", "2.0.0", plan["selected"])
    baseline = Skill.from_bundle("baseline", "1.0.0", plan["baseline"])
    vault, cwd = root / "sealed-skills", root / "empty-project"
    vault.mkdir(mode=0o700)
    cwd.mkdir(mode=0o700)
    old_vault, old_pin = _seal(vault, candidate)
    new_vault, new_pin = _seal(vault, baseline)
    skills = {"candidate": candidate.pin(old_pin), "baseline": baseline.pin(new_pin)}
    authority = ("--principal", "receiver-operator", "--expect-artifact-sha256", pin)
    decision("receiver-adopt", *authority)
    adopted = _bind(work, "in-flight", "candidate", OLD_INPUT, "o2-original-candidate", skills)
    installed = _install(home, candidate, old_vault, old_pin)
    _capture_wire(model)

    def create(socket, request_id, skill):
        return rpc(socket, "session.create", {"request_id": request_id, "source": "tool",
                   "cwd": str(cwd), "skills": [skill.name], "toolsets": []})["session_id"]

    def submit(socket, session, marker, input_id):
        reply = rpc(socket, "prompt.submit", {"session_id": session, "input_id": input_id, "text": marker})
        assert reply["status"] == "queued"
        return reply["admission_id"]

    def receipt(socket, session, admission):
        return rpc(socket, "prompt.receipt", {"session_id": session, "admission_id": admission, "include_result": True})

    def lookup(socket, session, attempt, digest):
        return rpc(socket, "prompt.lookup_receipt", {
            "session_id": session, "request_id": attempt.attempt_id, "principal_id": principal,
            "input_digest": digest, "include_result": True,
        })["receipt"]

    def launch(socket, descriptor, attempt, skill):
        frozen = attempt.payload["native_input"]
        assert frozen["input_id"] == attempt.attempt_id and attempt.payload["native_skill"]["name"] == skill.name
        assert content_hash(attempt.payload) == attempt.payload_hash
        assert sha256(frozen["text"].encode("utf-8")).hexdigest() == frozen["sha256"] != attempt.payload_hash
        session = create(socket, frozen["create_id"], skill)
        binding = receiver.attach_native_binding(MISSION, attempt.binding, authority=descriptor["instance_id"],
                                                 native_target=session, submission_principal=principal)
        assert receiver.claim(attempt.attempt_id, expected_native_binding=binding) is not None
        admission = submit(socket, session, frozen["text"], frozen["input_id"])
        original = lookup(socket, session, attempt, frozen["sha256"])
        assert original["admission_id"] == admission and original["ref"]["session_id"] == session
        assert lookup(socket, session, attempt, attempt.payload_hash) is None
        receiver.accept(attempt.attempt_id, admission)
        return session, admission

    def terminal(socket, session, admission):
        def observed():
            result = receipt(socket, session, admission)
            return result if result["status"] == "terminal" else None

        result = wait_until(observed, timeout=25, what="original native terminal receipt")
        assert result["outcome"] == "completed"
        return result

    def settle(socket, session, admission, result, wire, attempt, skill, sealed, skill_pin):
        frozen = attempt.payload["native_input"]
        assert lookup(socket, session, attempt, frozen["sha256"]) == result
        assert receipt(socket, session, admission) == result
        proof = _observe(home, session, admission, result, wire, frozen["text"], skill, sealed, skill_pin, attempt)
        usage = _terminal_usage(result, admission)
        assert usage is not None and usage[1] == 15
        proof.update(native_input_sha256=frozen["sha256"], native_terminal_reread=True,
                     native_input_id_sha256=sha256(frozen["input_id"].encode()).hexdigest(),
                     measured_tokens=usage[1], billed_cost=None)
        receiver.finish(attempt.attempt_id, admission, "completed",
                        result={**proof, "loaded_bundle_sha256": skill.bundle_sha256}, partial_usage=usage)
        with receiver.store.transaction(write=False) as db:
            rows = db.execute("SELECT id,amount,complete FROM usage WHERE attempt=?", (attempt.attempt_id,)).fetchall()
            assert [tuple(row) for row in rows] == [(*usage, 0)]
        settled = receiver.attempt(attempt.attempt_id)
        assert settled.state == "completed" and settled.native_id == admission and settled.payload_hash == attempt.payload_hash
        return proof

    with daemon(REPO, home, env, barrier=False) as (_, descriptor):
        with connect(home, descriptor) as socket:
            original, old_admission = launch(socket, descriptor, adopted, candidate)
            original_policy = _policy(home, original)
            assert model.entered.wait(15), "original turn did not reach the loopback peer"
            assert receipt(socket, original, old_admission)["status"] == "started"
            assert sha256(installed.read_bytes()).hexdigest() == old_pin

            withdrawn = decision("receiver-withdraw", *authority)
            assert withdrawn["receiver_decision"] == "withdrawn" and withdrawn["bindings"]["in-flight"]["state"] == "running"
            assert withdrawn["bindings"]["in-flight"]["payload_sha256"] == adopted.payload_hash
            assert receipt(socket, original, old_admission)["status"] == "started"
            installed.unlink()
            installed.parent.rmdir()
            try:
                _bind(work, "new", "candidate", NEW_INPUT, "o2-forbidden-managed-candidate", skills)
            except ValueError as error:
                denied = str(error)
                assert denied == "receiver candidate withdrawn"
            else:
                raise AssertionError("the managed receiver accepted a new withdrawn candidate")
            try:
                create(socket, "o2-rejected-after-withdrawal", candidate)
            except RuntimeError as error:
                assert "'message': 'unknown_skill'" in str(error), error
            else:
                raise AssertionError("a new Gateway session loaded the withdrawn skill")
            assert len(model.wire) == 1

            bound = _bind(work, "new", None, NEW_INPUT, "o2-new-baseline", skills)
            _install(home, baseline, new_vault, new_pin)
            replacement, new_admission = launch(socket, descriptor, bound, baseline)
            new_terminal = terminal(socket, replacement, new_admission)
            assert receipt(socket, original, old_admission)["status"] == "started"
            model.release.set()
            old_terminal = terminal(socket, original, old_admission)

        with connect(home, descriptor) as socket:
            assert create(socket, "o2-original-candidate", candidate) == original
            assert _policy(home, original) == original_policy
            assert len(model.wire) == 2
            old = settle(socket, original, old_admission, old_terminal, model.wire[0], adopted, candidate, old_vault, old_pin)
            new = settle(socket, replacement, new_admission, new_terminal, model.wire[1], bound, baseline, new_vault, new_pin)
            followup = submit(socket, original, FOLLOWUP_INPUT, "o2-old-session-new-input")
            followup_terminal = terminal(socket, original, followup)

    assert len(model.wire) == 3 and not model.unexpected_posts and not installed.exists() and not model.wrong_profile_auth
    late = _observe(home, original, followup, followup_terminal, model.wire[2], FOLLOWUP_INPUT,
                    candidate, old_vault, old_pin, adopted)
    assert (old["rendered_sha256"], old["native_policy_sha256"], old["stable_prompt_sha256"]) == (
        late["rendered_sha256"], late["native_policy_sha256"], late["stable_prompt_sha256"])
    assert old["stable_prompt_sha256"] == new["stable_prompt_sha256"]
    return {
        "scope": "isolated_local_gateway_synthetic_receiver",
        "receiver_evaluation_sha256": pin,
        "receiver_decisions": [event["decision"] for event in withdrawn["receiver_decisions"]],
        "withdrawn_requests": {"receiver": denied, "gateway": "unknown_skill"},
        "bindings": {"in-flight": old, "new": new},
        "exact_create_retry_kept_session": True,
        "original_finished_after_withdrawal": True,
        "profile_dotenv_verified": True,
        "old_session_direct_submit_bypasses_managed_binding": True,
        "post_withdrawal_old_session_rendered_sha256": late["rendered_sha256"],
        "post_withdrawal_old_session_wire_request_sha256": late["wire_request_sha256"],
        "loopback_requests": len(model.wire),
        "loopback_metadata_probes": model.metadata_probes,
        "recovery_submissions": 0,
        "paid_model_calls": 0,
        "external_messages": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    args = parser.parse_args()
    if os.path.lexists(REPO / ".env"):
        parser.error("checkout .env is present; use an isolated clean source view")
    if not __debug__:
        parser.error("the probe requires assertions to be enabled")
    sys.path[:0] = [str(REPO), str(INTEGRATION), str(args.runtime.resolve() / "src")]
    from hermes_kernel import exercise

    print(json.dumps(exercise(REPO, scenario=partial(_scenario, runtime=args.runtime.resolve())), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
