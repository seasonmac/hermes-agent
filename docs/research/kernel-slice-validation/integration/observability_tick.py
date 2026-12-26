"""Capture one O1 sample through the observation plan's authenticated node routes."""

import argparse
from datetime import UTC, datetime
from functools import partial
import json
from pathlib import Path
import stat

from observability import GATES
from observability_capture import _capture_interval, _load_plan, _private, capture_checkpoint, preflight_capture


def _now():
    return datetime.now(UTC)


def capture_tick(manifest, plan_path, plan_sha256, gate, *, bind, clock=_now, required_scope="field", terminal=None):
    """Read the frozen pair once and commit a sample only after both replies."""
    manifest = Path(manifest)
    directory = manifest.parent.resolve(strict=True)
    _private(directory, stat.S_ISDIR)
    plan_file = Path(plan_path)
    _private(plan_file, stat.S_ISREG)
    plan_file = plan_file.resolve(strict=True)
    if not plan_file.is_relative_to(directory) or plan_file == directory / manifest.name:
        raise ValueError("frozen observation plan must be separate and inside the archive")
    reference = {"path": plan_file.relative_to(directory).as_posix(), "sha256": plan_sha256}
    plan, identity = _load_plan(directory, reference, plan_sha256)
    if identity["scope"] != required_scope or gate not in plan["maximum_gap_seconds"]:
        raise ValueError("gate or scope is outside the frozen observation plan")

    started = clock()
    _capture_interval(plan, started, started)
    preflight_capture(directory / manifest.name, gate, header=identity, plan_reference=reference,
                      expected_plan_sha256=plan_sha256, started=started)
    read = bind(plan_file, plan_sha256, gate)
    receipts = {node: read(node) for node in identity["node_versions"]}
    return capture_checkpoint(manifest, gate, plan_reference=reference, expected_plan_sha256=plan_sha256,
                              receipts=receipts, started_at=started, as_of=clock(), terminal=terminal)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--route", type=Path, required=True)
    parser.add_argument("--route-sha256", required=True)
    parser.add_argument("--gate", choices=tuple(GATES), required=True)
    disposition = parser.add_mutually_exclusive_group()
    disposition.add_argument("--complete", action="store_true")
    disposition.add_argument("--terminate", metavar="REASON")
    args = parser.parse_args()
    terminal = None
    if args.complete:
        terminal = {"gate": args.gate, "status": "completed"}
    elif args.terminate is not None:
        terminal = {"gate": args.gate, "status": "terminated", "exit_reason": args.terminate}

    from observability_node_readback import bind_node_readback

    bind = partial(bind_node_readback, routes=(args.route, args.route_sha256))
    try:
        reference = capture_tick(args.manifest, args.plan, args.plan_sha256, args.gate, bind=bind, terminal=terminal)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(reference, sort_keys=True))


if __name__ == "__main__":
    main()
