"""Capture the scoped C4 sources with the existing reproducibility packer."""

import argparse
from pathlib import Path
import sys
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rebuild


INTEGRATION = (
    "c4_advisory_boundary.py",
    "c4_advisory_receipt.py",
    "c4_advisory_transport.py",
    "c4_advisory_wire.py",
    "c4_advisory_worker.py",
    "c4_authorized_commands.py",
    "c4_native_router.py",
    "c4_sealed_source_connector.py",
    "c4_source_observer.py",
    "context_subscription.py",
    "native_mission_worker.py",
    "private_evidence_handoff.py",
    "private_mission_transport.py",
    "private_primary_evidence_identity.py",
    "request_routing.py",
    "source_revalidation.py",
    "two_hermes_ssh.py",
    "work_handoff.py",
)
RUNTIME = (
    "__init__.py",
    "collaboration.py",
    "feishu_bridge.py",
    "kernel.py",
    "messaging.py",
    "mission.py",
    "native.py",
    "native_results.py",
    "nodes.py",
    "opportunity.py",
    "phase.py",
    "recovery.py",
    "runner.py",
    "schema.sql",
    "store.py",
    "wire.py",
    "workflow.py",
)


def entries(hermes, runtime):
    integration = hermes.resolve() / rebuild.HERMES.removeprefix("hermes-agent/")
    engine = runtime.resolve() / rebuild.RUNTIME.removeprefix("collaboration-runtime/")
    paths = {rebuild.HERMES + name: integration / name for name in INTEGRATION}
    paths.update({rebuild.RUNTIME + name: engine / name for name in RUNTIME})
    if any(path.resolve() != path or not path.is_file() for path in paths.values()):
        raise ValueError("C4 source inventory requires original regular files")
    return {name: path.read_bytes() for name, path in sorted(paths.items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release", type=rebuild.release_arg, required=True)
    args = parser.parse_args()
    # Capture and build use the same path mapping, deterministic ZIP writer, and tree verifier.
    with patch.object(rebuild, "entries", entries):
        rebuild.capture(args)


if __name__ == "__main__":
    main()
