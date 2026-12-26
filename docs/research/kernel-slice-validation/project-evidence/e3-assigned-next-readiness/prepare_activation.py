"""Prepare the sealed E3 release in local scratch without activating it."""

import argparse
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import plistlib
import runpy
import shutil
import stat
import tempfile
from types import SimpleNamespace


HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1] / "reproducibility"
RELEASE = "4f21b4e69f41bff64eb81ef56cdfb1075188c7cbad98860f15cec3e19eeb7c99"
BASE = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"
OLD_PUBLIC = "c23c8cb4e3a7ac8cdcfb84e152f14006e4aee77e91cfe525088c34f89ae36990"
NEW_PUBLIC = "80943596402b721aaa33a8e1366440ea5d8600b9778605f0ffbf3f033ae48d36"
CLOSED = "e1ab709af162034b3557d4ce57f310b4f0c3752a6e6bf000953ce9bd573d7046"
HANDOFF_RECEIPT = HERE / "4f21b4e6-handoff-receipt.json"
HANDOFF_RECEIPT_SHA256 = "800961a89769a0660ef54eefd9b637c23c992a9dfcf93cd8c6dbe9227ef9bc68"
SERVICE = "private_feishu_service.py"
PUBLIC_FILE = "native_mission_worker.py"
CLOSED_FILE = "native_generation_worker.py"
BASE_FILES = ("controller_config", "default_template", "launch_plist", "policy")
NODES = {"mac", "ubuntu"}


def _pin(raw):
    return sha256(raw).hexdigest()


def _plain(path, *, directory=False, private=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or not path.is_absolute() or path.resolve() != path
            or private and (info.st_mode & 0o077 or info.st_uid != os.getuid())):
        raise ValueError(f"expected a plain {'private ' if private else ''}{path.name}")
    return stat.S_IMODE(info.st_mode)


def _pinned(path, pin, *, private=False):
    _plain(path, private=private)
    raw = path.read_bytes()
    if _pin(raw) != pin:
        raise ValueError(f"pinned file differs: {path.name}")
    return raw


def _handoff(archive):
    receipt = json.loads(_pinned(HANDOFF_RECEIPT, HANDOFF_RECEIPT_SHA256))
    if (receipt["archive_basename"] != archive.name or _plain(archive, directory=True, private=True) != 0o500
            or receipt["candidate_release"] != RELEASE or receipt["candidate_public_worker_sha256"] != NEW_PUBLIC):
        raise ValueError("unexpected sealed activation handoff")
    raw = {}
    for name, pin in receipt["files"].items():
        if Path(name).name != name or _plain(archive / name, private=True) != 0o400:
            raise ValueError("expected a sealed activation handoff member")
        raw[name] = _pinned(archive / name, pin, private=True)
    return json.loads(raw["deployment-intent.json"]), json.loads(raw["current-route-readback.json"]), raw[
        "prospective-default-template.json"
    ]


def _tree(path, release, digest, *, role):
    _plain(path, directory=True)
    files = {}
    for member in path.rglob("*"):
        if member.is_symlink() or not (member.is_dir() or member.is_file()):
            raise ValueError(f"{role} controller tree contains a link or special file")
        if member.is_file():
            files[member.relative_to(path).as_posix()] = member.read_bytes()
    if len(files) != 96 or digest(files) != release:
        raise ValueError(f"{role} controller tree differs from its 96-file pin")
    return files


def _source_release(intent):
    stage = KIT / "releases" / RELEASE[:8]
    proof = json.loads(_pinned(stage / "rebuild-proof.json", intent["candidate_rebuild_proof_sha256"]))
    lock = json.loads((stage / "source-lock.json").read_bytes())
    if (intent["schema"] != 1 or intent["controller_release"] != RELEASE or intent["controller_files"] != 96
            or lock["release_tree_sha256"] != RELEASE or proof["release"] != RELEASE
            or proof["source_archive_sha256"] != lock["source_archive_sha256"]
            or lock["source_archive_sha256"] != intent["controller_source_archive_sha256"]
            or proof["replay_sha256"] != intent["cold_verification_sha256"]
            or intent["remote_worker_file_count_requested"] != 1
            or any(intent[key] for key in ("controller_switch_authorized", "controller_switches_performed",
                                           "worker_transfer_authorized", "worker_transfers_performed"))
            or any(intent[key] is not True for key in ("default_optional_flags_absent", "operator_allowlists_unchanged",
                                                       "previous_controller_and_worker_retained"))):
        raise ValueError("activation intent differs from its frozen release or scope")
    return stage


def _baseline(base):
    raw = {}
    for key in BASE_FILES:
        try:
            raw[key] = _pinned(Path(base[key + "_path"]), base[key + "_sha256"], private=True)
        except (ValueError, OSError) as error:
            raise ValueError(f"baseline file differs: {key}") from error
    return raw


def _workers(intent, readback, current, proposed, candidate):
    for key in ("nodes", "closed_nodes"):
        if current[key].keys() != NODES or proposed[key].keys() != NODES:
            raise ValueError("activation requires the two frozen public and closed routes")
    if current["closed_nodes"] != proposed["closed_nodes"]:
        raise ValueError("closed route changed in prospective default template")
    if ({k: v for k, v in current.items() if k != "nodes"} != {k: v for k, v in proposed.items() if k != "nodes"}
            or any(k in current for k in ("group_proposer_assigned_reads_v1", "private_file_acceptance_v1"))):
        raise ValueError("prospective default changes more than public executable pins")
    original = readback["nodes"]
    targets = intent["local_and_single_remote_public_worker"]
    if original.keys() != NODES or targets.keys() != NODES:
        raise ValueError("activation requires worker evidence for both nodes")
    if (readback["observed_controller_release"] != BASE or readback["authenticated_loopback_read_only"] is not True
            or readback["default_template_sha256"] != intent["baseline"]["default_template_sha256"]):
        raise ValueError("archived worker roles do not bind the frozen predecessor")
    raw = candidate[PUBLIC_FILE]
    if _pin(raw) != NEW_PUBLIC or _pin(candidate[CLOSED_FILE]) != CLOSED:
        raise ValueError("candidate worker executable pins differ")

    result = {}
    for name in ("mac", "ubuntu"):
        old, new, closed = current["nodes"][name], proposed["nodes"][name], current["closed_nodes"][name]
        item = targets[name]
        if original[name]["worker_sha256"] != [OLD_PUBLIC, CLOSED]:
            raise ValueError(f"archived worker roles differ for {name}")
        old_path = Path(old["worker"])
        new_path = old_path.parent.with_name(NEW_PUBLIC) / PUBLIC_FILE
        if (old_path.name != PUBLIC_FILE or old_path.parent.name != OLD_PUBLIC or not old_path.is_absolute()
                or old["sha256"] != OLD_PUBLIC or new != dict(old, worker=str(new_path), sha256=NEW_PUBLIC)
                or item["old_worker_preserved"] != str(old_path) or item["new_versioned_destination"] != str(new_path)
                or item["source"] != str(Path(intent["controller_source_tree"]) / PUBLIC_FILE)
                or item["source_bytes"] != len(raw) or item["source_sha256"] != NEW_PUBLIC):
            raise ValueError(f"invalid versioned public worker binding for {name}")
        closed_path = Path(closed["worker"])
        if (closed_path.name != CLOSED_FILE or not closed_path.is_absolute() or closed["sha256"] != CLOSED
                or item["closed_worker_sha256_unchanged"] != CLOSED or closed["hostname"] != old["hostname"]
                or old.get("ssh") != item.get("recorded_target") or closed.get("ssh") != old.get("ssh")
                or bool(old.get("ssh")) != (name == "ubuntu")):
            raise ValueError(f"closed route or transport binding differs for {name}")
        already_present = None
        if name == "mac":
            _pinned(old_path, OLD_PUBLIC, private=True)
            _pinned(closed_path, CLOSED, private=True)
            already_present = os.path.lexists(new_path)
            if already_present:
                _pinned(new_path, NEW_PUBLIC, private=True)
        result[name] = {"actual": name == "mac", "prospective_present": already_present,
                        "public_sha256": OLD_PUBLIC, "closed_sha256": CLOSED, "prospective_sha256": NEW_PUBLIC,
                        "public": str(old_path), "closed": str(closed_path), "prospective": str(new_path),
                        "hostname": old["hostname"], "ssh": old.get("ssh")}
    return result


def _launch(base, raw, target, policy_path, template_path):
    launch = plistlib.loads(raw["launch_plist"])
    args = launch["ProgramArguments"]
    label = launch["Label"]
    old_tree = Path(base["source_controller_dir"])
    expected = ["-B", str(old_tree / SERVICE), "--config", base["controller_config_path"],
                "--private-config", base["policy_path"], "serve"]
    if (args[1:] != expected or not Path(args[0]).is_absolute() or "Program" in launch
            or label != Path(base["launch_plist_path"]).stem
            or launch["EnvironmentVariables"]["PYTHONPATH"] != str(old_tree)):
        raise ValueError("baseline launch plist does not bind the frozen predecessor")
    policy = json.loads(raw["policy"])
    if policy["template"] != base["default_template_path"]:
        raise ValueError("baseline policy does not bind the frozen default template")
    args[2], args[6] = str(target / SERVICE), str(policy_path)
    launch["EnvironmentVariables"]["PYTHONPATH"] = str(target)
    policy["template"] = str(template_path)
    return plistlib.dumps(launch), _json(policy), label


def _json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def _scratch(path, protected):
    temp = Path(tempfile.gettempdir()).resolve()
    if (path == temp or not path.is_relative_to(temp) or path.is_symlink()
            or any(path.is_relative_to(root) or root.is_relative_to(path) for root in protected)
            or _plain(path, directory=True, private=True) != 0o700):
        raise ValueError("scratch must be a separate owner-private directory within system temp")


def _plan(intent, label, destinations, workers, artifacts):
    domain = f"gui/{os.getuid()}"
    return {"schema": "hermes-e3-4f21-activation-preparation-v1", "activation_ready": False,
            "baseline": intent["baseline"], "candidate_release": RELEASE, "controller_files": 96,
            "source_archive_sha256": intent["controller_source_archive_sha256"],
            "cold_verification_sha256": intent["cold_verification_sha256"], "label": label,
            "destinations": {key: str(path) for key, path in destinations.items()},
            "worker_readback": workers, "worker_source": f"controller/{RELEASE}/{PUBLIC_FILE}",
            "worker_sha256": NEW_PUBLIC, "artifacts": {name: _pin(raw) for name, raw in artifacts.items()},
            "launchd": {"domain": domain, "service": f"{domain}/{label}", "plist_mode": "0600"},
            "before_activation": [
                "Obtain explicit approval for the Mac controller switch, the Mac public worker and one Ubuntu public worker file.",
                "Refresh authenticated two-node readback of the exact predecessor, policy, plist, worker roles, private roster and health. Confirm no in-flight work, unconsumed grants, pending projections or unmatched terminal updates.",
                "Install only the public executable at each content-addressed target and re-read both new and both retained closed pins. Leave the old workers available.",
                "Install the exact 96-file controller and the two versioned policy files at their recorded destinations. Preserve the predecessor and its policy files.",
                "Recheck the live predecessor and protected hashes immediately before switching. Boot out the recorded service, wait for it to stop, atomically replace its plist with activation.plist at mode 0600, then bootstrap that plist in the recorded domain.",
                "Read back the running candidate, exact default template, both worker roles, health and unchanged shared ledger. Keep field admission separate.",
            ],
            "rollback": [
                "If activation or post-switch verification fails, boot out the candidate service if loaded and wait for it to stop. Atomically restore rollback.plist at mode 0600 and bootstrap that plist in the recorded domain.",
                "Verify the running c7ffb979 controller, original policy and template, retained workers, health and unchanged shared ledger.",
            ]}


def prepare(archive, *, scratch):
    """Produce a sealed private preview and immutable rollback inputs, with no live writes."""
    intent, readback, template_raw = _handoff(archive)
    source_release = _source_release(intent)
    base = intent["baseline"]
    origin, source, target = (Path(path) for path in (base["source_controller_dir"], intent["controller_source_tree"],
                                                     intent["controller_destination_tree"]))
    policy_dir = origin.parent.parent / f"private-e3-{RELEASE[:8]}-policy"
    if (base["controller_release"] != BASE or origin.name != BASE or target != origin.with_name(RELEASE)
            or source.name != RELEASE or Path(intent["prospective_default_template"]) != archive / "prospective-default-template.json"
            or _pin(template_raw) != intent["prospective_default_template_sha256"]):
        raise ValueError("activation paths differ from the frozen predecessor, successor or template")
    rebuild = runpy.run_path(str(KIT / "rebuild.py"))
    _tree(origin, BASE, rebuild["tree_digest"], role="baseline")
    candidate = _tree(source, RELEASE, rebuild["tree_digest"], role="candidate")
    if os.path.lexists(target):
        _tree(target, RELEASE, rebuild["tree_digest"], role="destination")
    if os.path.lexists(policy_dir):
        raise ValueError("versioned policy destination already exists")
    raw = _baseline(base)
    workers = _workers(intent, readback, json.loads(raw["default_template"]), json.loads(template_raw), candidate)
    destinations = {"controller": target, "policy": policy_dir / "private.json", "template": policy_dir / "template.json",
                    "launch_plist": Path(base["launch_plist_path"])}
    plist, policy, label = _launch(base, raw, target, destinations["policy"], destinations["template"])
    protected = [archive, source, origin.parent.parent, *[Path(base[k + "_path"]).parent for k in BASE_FILES],
                 *[Path(workers["mac"][role]).parent for role in ("closed", "public", "prospective")]]
    _scratch(scratch, protected)
    artifacts = {"activation.plist": plist, "prospective-policy.json": policy, "prospective-template.json": template_raw,
                 "rollback.plist": raw["launch_plist"], "rollback-policy.json": raw["policy"],
                 "rollback-template.json": raw["default_template"]}
    plan = _plan(intent, label, destinations, workers, artifacts)

    output = Path(tempfile.mkdtemp(prefix=f"hermes-e3-{RELEASE[:8]}-", dir=scratch))
    try:
        with redirect_stdout(io.StringIO()):
            rebuild["build"](SimpleNamespace(source=source_release, output=output / "controller", release=RELEASE))
        built = _tree(output / "controller" / RELEASE, RELEASE, rebuild["tree_digest"], role="rebuilt")
        if built != candidate:
            raise ValueError("rebuilt controller tree differs from the declared candidate")
        for name, data in {**artifacts, "activation-plan.json": _json(plan)}.items():
            (output / name).write_bytes(data)
        for path in sorted(output.rglob("*"), key=lambda item: len(item.parts), reverse=True):
            path.chmod(0o500 if path.is_dir() else 0o400)
        output.chmod(0o500)
    except BaseException:
        for path in (output, *output.rglob("*")):
            if path.is_dir():
                path.chmod(0o700)
        shutil.rmtree(output)
        raise
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handoff", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True, help="existing 0700 directory within system temp")
    cli = parser.parse_args()
    try:
        path = prepare(cli.handoff, scratch=cli.scratch)
    except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException) as error:
        raise SystemExit(f"activation preparation refused: {error}") from None
    print(json.dumps({"prepared": str(path), "plan_sha256": _pin((path / "activation-plan.json").read_bytes()),
                      "activation_ready": False}, sort_keys=True))
