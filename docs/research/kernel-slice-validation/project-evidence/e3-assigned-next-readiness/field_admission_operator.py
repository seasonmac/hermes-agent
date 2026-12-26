"""Temporarily serve one field route using an already activated local controller."""

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import plistlib
import runpy
from threading import Thread
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from collab_runtime.feishu_bridge import server
from field_admission import _canonical, _consume_original, _private_folder, _sha
from prepare_activation import KIT, SERVICE, _pinned, _plain, _tree


@dataclass(frozen=True)
class _Service:
    domain: str
    service: str
    plist: Path
    args: list[str]
    config: dict
    policy: dict
    template: dict


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _original(activation_plan):
    plan_path, pin = activation_plan
    plan = json.loads(_pinned(Path(plan_path), pin, private=True))
    launchd, base, files, destinations = (plan[key] for key in ("launchd", "baseline", "artifacts", "destinations"))
    domain, label = f"gui/{os.getuid()}", plan["label"]
    plist, tree, policy_path, template_path = (
        Path(destinations[key]) for key in ("launch_plist", "controller", "policy", "template")
    )
    roster = Path(base["controller_config_path"])
    if (
        plan["schema"] != "hermes-e3-4f21-activation-preparation-v1"
        or plan["activation_ready"] is not False
        or plan["controller_files"] != 96
        or launchd != {"domain": domain, "service": f"{domain}/{label}", "plist_mode": "0600"}
        or plist != Path(base["launch_plist_path"])
        or plist.stem != label
        or tree.name != plan["candidate_release"]
        or _plain(plist, private=True) != 0o600
    ):
        raise ValueError("activation plan does not bind an existing controller service")
    launch = plistlib.loads(_pinned(plist, files["activation.plist"], private=True))
    args = launch["ProgramArguments"]
    if (
        not Path(args[0]).is_absolute()
        or args[1:] != ["-B", str(tree / SERVICE), "--config", str(roster), "--private-config", str(policy_path), "serve"]
        or launch["Label"] != label or "Program" in launch
        or launch["EnvironmentVariables"]["PYTHONPATH"] != str(tree)
    ):
        raise ValueError("activation plan does not bind the exact original service command")
    tree_digest = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"]
    _tree(tree, plan["candidate_release"], tree_digest, role="active")
    config, policy, template = (
        json.loads(_pinned(path, checksum, private=True))
        for path, checksum in (
            (roster, base["controller_config_sha256"]), (policy_path, files["prospective-policy.json"]),
            (template_path, files["prospective-template.json"]),
        )
    )
    if (policy["template"] != str(template_path) or set(config["nodes"]) != {"mac", "ubuntu"}
            or type(config["port"]) is not int or not 1 <= config["port"] <= 65535):
        raise ValueError("original service is outside the exact loopback route")
    return _Service(domain, launchd["service"], plist, args, config, policy, template)


def _health(service):
    http = build_opener(ProxyHandler({}), _NoRedirect())
    for node in ("mac", "ubuntu"):
        req = Request(f"http://127.0.0.1:{service.config['port']}/v1/outbox", data=b"{}", headers={
            "Authorization": "Bearer " + service.config["nodes"][node]["token"],
            "Content-Type": "application/json",
        })
        with http.open(req, timeout=5) as result:
            if not isinstance(json.load(result).get("projections"), list):
                raise ValueError("original controller did not return authenticated outbox health")


@contextmanager
def _listen(route, port):
    with server(route, port) as http:
        # Drain accepted callbacks before the original job runner can reclaim the port.
        http.daemon_threads = False
        http.RequestHandlerClass.timeout = 5
        thread = Thread(target=http.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            yield
        finally:
            http.shutdown()
            thread.join()


def _receipt(activation_plan, original):
    return _canonical({"schema": "hermes-e3-admission-restore-v1", "activation_plan_sha256": activation_plan[1],
                       "service": original.service, "original_command_sha256": _sha(_canonical(original.args))})


def _restore(activation_plan, original, supervisor, receipt):
    if _original(activation_plan) != original:
        raise ValueError("original controller changed before restoration")
    finished = receipt.with_suffix(receipt.suffix + ".restored")
    seal = _sha(_receipt(activation_plan, original))
    _pinned(receipt, seal, private=True)
    if os.path.lexists(finished):
        _pinned(finished, _sha((seal + "\n").encode()), private=True)
    elif supervisor.read(original.service) is None:
        supervisor.start(original.domain, original.plist, original.args)
    if supervisor.read(original.service) != original.args:
        raise ValueError("original controller process did not restore")
    _health(original)
    if not os.path.lexists(finished):
        _consume_original(finished, (seal + "\n").encode())


@contextmanager
def admission_route(route, *, activation_plan, supervisor, recovery_receipt):
    """Bind ``start_original_window``'s route with the authorized local supervisor.

    The supervisor owns exclusive service access and bounded, exact launchd
    operations. Supply an unused receipt path in the owner-private window
    directory. The listener starts no job dispatcher. This operation never
    replaces the activated plist, policy or template.
    """
    recovery = Path(recovery_receipt)
    _private_folder(recovery.parent)
    original = _original(activation_plan)
    with supervisor.exclusive(original.service):
        if (
            _original(activation_plan) != original or supervisor.read(original.service) != original.args
            or (route.lead, route.peer) != ("mac", "ubuntu")
            or (route.config, route.private, route.template) != (original.config, original.policy, original.template)
            or os.path.lexists(recovery.with_suffix(recovery.suffix + ".restored"))
        ):
            raise ValueError("original controller or temporary route differs from the frozen activation")
        _health(original)
        _consume_original(recovery, _receipt(activation_plan, original))
        try:
            supervisor.stop(original.service, original.args)
            supervisor.wait_stopped(original.service)
            with _listen(route, original.config["port"]):
                _health(original)
                yield
        finally:
            _restore(activation_plan, original, supervisor, recovery)


def restore_original(*, activation_plan, supervisor, recovery_receipt):
    """Operator recovery entry for an interrupted intake, using its durable receipt.

    Run with the same approved plan, supervisor and receipt after confirming the
    temporary process exited. A completed receipt verifies existing health and
    cannot start the service again. A changed plist or live service needs review.
    """
    receipt = Path(recovery_receipt)
    _private_folder(receipt.parent)
    original = _original(activation_plan)
    with supervisor.exclusive(original.service):
        _restore(activation_plan, original, supervisor, receipt)
