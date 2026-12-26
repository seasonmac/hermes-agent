"""Read fresh process facts from an approved resident controller on loopback."""

from dataclasses import fields, replace
from datetime import UTC, datetime
import hmac
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from field_admission import _canonical, _sha
from field_admission_operator import _NoRedirect
from field_resident_observer import ResidentProcess, _utc
from prepare_activation import _pinned, _plain


_REQUEST_DOMAIN = b"hermes-resident-witness-request-v1\x00"
_RESPONSE_DOMAIN = b"hermes-resident-witness-response-v1\x00"
_FIELDS = frozenset(field.name for field in fields(ResidentProcess))
_ROLES = ("mac", "ubuntu")


def _proof(token, domain, content):
    return hmac.digest(token.encode(), domain + _canonical(content), "sha256").hex()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("resident witness contains duplicate fields")
    return result


def _read_role(open_http, endpoint, role, token, pid, port):
    nonce = token_hex(32)
    body = {"role": role, "challenge": nonce, "proof": _proof(token, _REQUEST_DOMAIN, [role, nonce])}
    request = Request(endpoint, data=_canonical(body), headers={"Content-Type": "application/json"}, method="POST")
    started = datetime.now(UTC)
    with open_http(request, timeout=3) as response:
        if response.status != 200 or response.geturl() != endpoint:
            raise ValueError("resident witness endpoint or HTTP status changed")
        raw = response.read(16385)
    finished = datetime.now(UTC)
    if len(raw) > 16384:
        raise ValueError("resident witness response is out of scope")
    result = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(result, dict) or set(result) != _FIELDS | {"role", "challenge", "proof"}:
        raise ValueError("resident witness response is out of scope")
    proof = result.pop("proof")
    if (not isinstance(proof, str) or re.fullmatch(r"[0-9a-f]{64}", proof) is None
            or not hmac.compare_digest(proof, _proof(token, _RESPONSE_DOMAIN, result))
            or result.pop("role") != role or result.pop("challenge") != nonce):
        raise ValueError("resident witness challenge or proof is invalid")
    for field in ("checked_at_utc", "started_at_utc"):
        result[field] = datetime.fromisoformat(result[field])
        if not _utc(result[field]):
            raise ValueError("resident witness contains a non-UTC timestamp")
    process = ResidentProcess(**result)
    if (type(process.pid) is not int or type(process.listener_pid) is not int
            or process.pid != pid or process.listener_pid != pid
            or type(process.listener_port) is not int or process.listener_port != port
            or type(process.database_device) is not int or process.database_device < 0
            or type(process.database_inode) is not int or process.database_inode <= 0
            or not isinstance(process.boot_id, str) or not process.boot_id.strip()
            or not Path(process.package).is_absolute() or not Path(process.database).is_absolute()
            or not process.started_at_utc < process.checked_at_utc
            or not started <= process.checked_at_utc <= finished):
        raise ValueError("resident witness is stale or disagrees with the registered process")
    return process


def bind_owner_process(configuration, *, registered_pid, open_http=None):
    """Bind two independent challenge responses to one registered local process."""
    path, pin = configuration
    path = Path(path)
    _plain(path.parent, directory=True, private=True)
    opener = open_http or build_opener(ProxyHandler({}), _NoRedirect()).open

    def read():
        try:
            config = json.loads(_pinned(path, pin, private=True), object_pairs_hook=_unique)
            port, nodes = config["port"], config["nodes"]
            tokens = {role: nodes[role]["token"] for role in _ROLES}
            pid = registered_pid()
            if (config["lead"] != "mac" or set(nodes) != set(_ROLES)
                    or type(port) is not int or not 1 <= port <= 65535
                    or type(pid) is not int or pid <= 0
                    or not all(isinstance(token, str) and token.strip() for token in tokens.values())
                    or tokens["mac"] == tokens["ubuntu"]):
                raise ValueError("resident witness requires exact independent loopback roles")
            endpoint = f"http://127.0.0.1:{port}/v1/resident-witness"
            first, second = [_read_role(opener, endpoint, role, tokens[role], pid, port) for role in _ROLES]
            after = registered_pid()
            if (type(after) is not int or after != pid or second.checked_at_utc < first.checked_at_utc
                    or replace(first, checked_at_utc=second.checked_at_utc) != second):
                raise ValueError("resident witness roles or registered process disagree")
        except (AttributeError, KeyError, OSError, TypeError, URLError, ValueError, UnicodeError) as error:
            raise ValueError("unable to verify the exact resident witness") from error
        return second

    return read


def bind_registered_owner_process(cutover_plan, *, approval, query_launchd=None, open_http=None):
    """Combine the local role proofs with the approved launchd registration."""
    from activate_controller import LaunchdController
    from field_controller_readback import _registered_pid
    from field_resident_cutover import _plan, _target

    plan, live = _plan(cutover_plan, approval)
    target = _target(plan["targets"]["candidate"], plan["config"][0], live)
    service = f"gui/{os.getuid()}/{live.stem}"
    query = query_launchd or (lambda name: LaunchdController._call("print", name))

    def pid():
        _plain(live, private=True)
        if live.read_bytes() != target.plist:
            raise ValueError("resident witness launch plist changed")
        return _registered_pid(query, service, live, list(target.command))

    process = bind_owner_process(tuple(plan["config"]), registered_pid=pid, open_http=open_http)

    def read():
        result = process()
        if (result.release != target.release or Path(result.package) != target.package.parent
                or (result.database, result.database_device, result.database_inode)
                != (plan["store"]["path"], plan["store"]["device"], plan["store"]["inode"])):
            raise ValueError("resident witness disagrees with the approved candidate or store")
        if (result.controller_roster_sha256 != plan["config"][1]
                or result.policy_sha256 != _sha(_canonical(target.policy))
                or result.default_template_sha256 != target.template_sha256):
            raise ValueError("resident witness loaded settings differ from the approved candidate")
        return result

    return read


def bind_installed_resident_observer(cutover_plan, *, approval, scratch, plan_sha256,
                                      query_launchd=None, open_http=None):
    """Construct the live owner binding and read-only observer from one approved candidate."""
    from field_admission import load_prepared
    from field_resident_cutover import _plan, _target
    from field_resident_observer import bind_resident_observer, process_instance_sha256
    from field_resident_operator import ResidentController
    from field_rollback_compatibility import _original_scope

    plan, live = _plan(cutover_plan, approval)
    field, _ = load_prepared(Path(scratch), plan_sha256)
    if _original_scope(plan["field_scope"]) != (
        plan_sha256, {window["mission"]: window["id"] for window in field["windows"]},
    ):
        raise ValueError("resident witness scope differs from the original field pair")
    inputs = plan["targets"]["candidate"]
    target = _target(inputs, plan["config"][0], live)
    package = target.package.parent
    read_process = bind_registered_owner_process(cutover_plan, approval=approval, query_launchd=query_launchd,
                                                  open_http=open_http)
    facts = read_process()
    resident = ResidentController(
        release=facts.release, package=facts.package, database=facts.database,
        owner_instance_sha256=process_instance_sha256(pid=facts.pid, boot_id=facts.boot_id,
                                                       started_at_utc=facts.started_at_utc),
        service_sha256=_sha((package / "private_feishu_service.py").read_bytes()),
        admission_sha256=_sha((package / "private_field_admission.py").read_bytes()),
        policy_sha256=facts.policy_sha256, database_device=facts.database_device, database_inode=facts.database_inode,
    )
    observe = bind_resident_observer(resident=resident, configuration=tuple(plan["config"]),
                                      policy=tuple(inputs["policy"]), template=tuple(inputs["template"]),
                                      scratch=Path(scratch), plan_sha256=plan_sha256,
                                      read_process=read_process, open_http=open_http)
    return resident, observe
