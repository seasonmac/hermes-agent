"""Capture the two authoring roots, or rebuild the sealed controller offline."""

import argparse
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
HERMES = "hermes-agent/docs/research/kernel-slice-validation/integration/"
RUNTIME = "collaboration-runtime/src/collab_runtime/"
RELEASE = "ecffc4cf05c2a764f45956fbaeab1441126f54f4dcd015c90d8a3bf53577ce29"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def entries(source, runtime):
    integration = source / HERMES.split("/", 1)[1]
    engine = runtime / "src/collab_runtime"
    paths = [*integration.glob("private_*.py"), integration / "native_mission_worker.py",
             integration / "native_generation_worker.py", integration / "two_hermes_ssh.py",
             *(integration / "browser-driver-history").glob("*.snapshot")]
    sources = {HERMES + p.relative_to(integration).as_posix(): p for p in paths}
    sources.update({RUNTIME + p.name: p for p in engine.iterdir()
                    if p.is_file() and p.suffix in {".py", ".json", ".sql"}})
    if any(p.is_symlink() for p in sources.values()):
        raise ValueError("source input contains a symlink")
    return {key: path.read_bytes() for key, path in sorted(sources.items())}


def layout(name):
    if any(part in {"", "..", "."} for part in name.split("/")) or "\\" in name:
        raise ValueError("invalid source path")
    if name.startswith(HERMES):
        return name.removeprefix(HERMES)
    if name.startswith(RUNTIME):
        return "collab_runtime/" + name.removeprefix(RUNTIME)
    raise ValueError("unrecognized source root")


def tree_digest(files):
    h = hashlib.sha256()
    for key, raw in sorted(files.items()):
        h.update(key.encode("utf-8") + b"\0" + hashlib.sha256(raw).digest())
    return h.hexdigest()


def release_arg(value):
    if re.fullmatch("[0-9a-f]{64}", value) is None:
        raise argparse.ArgumentTypeError("expected the pinned lowercase SHA-256 of the release")
    return value


def package(sources, release=RELEASE):
    files = {layout(k): v for k, v in sources.items()}
    if len(files) != len(sources) or tree_digest(files) != release:
        raise ValueError("source does not reproduce the sealed release")
    return files


def capture(args):
    sources = entries(args.hermes, args.runtime)
    package(sources, args.release)
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output) as temp:
        archive = Path(temp) / "source.zip"
        with ZipFile(archive, "w", compression=ZIP_STORED) as z:
            for key, raw in sources.items():
                info = ZipInfo(key, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                z.writestr(info, raw)
        digest = sha(archive.read_bytes())
        name = "source-" + digest + ".zip"
        lock = {"release_tree_sha256": args.release, "source_archive": name,
                "source_archive_sha256": digest,
                "files": {k: {"package_path": layout(k), "sha256": sha(v)}
                          for k, v in sources.items()}}
        (args.output / name).write_bytes(archive.read_bytes())
        (args.output / "source-lock.json").write_text(json.dumps(lock, indent=2) + "\n")
    print(json.dumps({"source_archive": name, "release": args.release, "files": len(sources)}))


def build(args):
    lock = json.loads((args.source / "source-lock.json").read_bytes())
    digest = release_arg(lock["source_archive_sha256"])
    if lock["release_tree_sha256"] != args.release or lock["source_archive"] != "source-" + digest + ".zip":
        raise ValueError("unexpected release lock")
    archive = args.source / lock["source_archive"]
    if sha(archive.read_bytes()) != digest:
        raise ValueError("source archive checksum mismatch")
    with ZipFile(archive) as z:
        if sorted(z.namelist()) != sorted(lock["files"]):
            raise ValueError("source inventory mismatch")
        sources = {key: z.read(key) for key in z.namelist()}
    for name, raw in sources.items():
        if lock["files"][name] != {"package_path": layout(name), "sha256": sha(raw)}:
            raise ValueError(f"source bytes or mapping differ for {name}")
    files = package(sources, args.release)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = args.output / args.release
    if dest.exists():
        raise FileExistsError(f"build requires a fresh destination: {dest}")
    with TemporaryDirectory(dir=args.output) as temp:
        stage = Path(temp) / "package"
        for key, raw in files.items():
            path = stage / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        actual = {p.relative_to(stage).as_posix(): p.read_bytes() for p in stage.rglob("*") if p.is_file()}
        if actual != files or tree_digest(actual) != args.release:
            raise ValueError("written release differs")
        stage.rename(dest)
    print(json.dumps({"release": args.release, "files": len(files), "output": str(dest)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    capture_parser = sub.add_parser("capture", help="read original authoring roots")
    capture_parser.add_argument("--hermes", type=Path, required=True)
    capture_parser.add_argument("--runtime", type=Path, required=True)
    capture_parser.add_argument("--output", type=Path, required=True)
    capture_parser.add_argument("--release", type=release_arg, default=RELEASE)
    capture_parser.set_defaults(run=capture)
    build_parser = sub.add_parser("build", help="build from the locked source archive")
    build_parser.add_argument("--source", type=Path, default=HERE, help="directory with the sealed source archive and lock")
    build_parser.add_argument("--release", type=release_arg, default=RELEASE)
    build_parser.add_argument("--output", type=Path, required=True)
    build_parser.set_defaults(run=build)
    args = parser.parse_args()
    args.run(args)
