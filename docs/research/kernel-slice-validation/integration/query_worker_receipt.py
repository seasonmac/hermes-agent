"""Read a historical terminal receipt against a frozen packet and worker pair, without starting Hermes."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys

PINS = {
    "v1": ("993803aea40cca7ac6e39f325d6d7bacd88f66a9d87361bdf5cdaf4b80afa789",
           "7ec45567a024f52fa314a2325df2c30bb2609fc6c475ed05c08c6935bc763290"),
    "v2": ("7fd9e618bd53ce059e9de621ea65b012d9ccaa04f1c34f1b1b0de9746dae0c7c",
           "8b92fa4d7d916c2aadb854ab942bd90b5f18202dcd6256ee895413bb87eafcc3"),
    "v3": ("1df41727e176b718a8d872d47f0e422d9770f64c25fb8e73b5b7e69be763f4dd",
           "f3f12f680ccb0ce3f7766f065d0a800d1cb8ca09dadab470ed469d78f636530b"),
    "v4": ("7a0b5f7d447aa422824a2191dd5ac73f3f46e21add0a323a5ecaf022da252ea5",
           "e0370551e1124bbf47fe23fbbe2453e24478bc26ebd1a310a439ee85654da160"),
    "v5": ("037b8ede2397e1dff59d346fd90731ebd578b0173d3dec680a2ef84572c5d40b",
           "4aabd002c7203079269b6131b15856d89d7466c923383947c80f9f85595f7e1e"),
    "v6": ("b16c3cabd655ac074d51ab97f42b18783a180fa02d734a12192b9c875b67a53e",
           "7e99949272960e6c0dea16fc8ae2d65a6a6c905417d551ffa74865e43082e967"),
    "v7": ("2e9926bc34dc2a44cd6294ff0ef263dbbb20d41bbbac2068161c160591c33ad0",
           "0bb41a311c36a1136c5839a435c0b9bcaee22bf3fd176f49afe0f097f4d73dbb"),
    "v8": ("480c8922609981930694b313ef57798b33dd227a6e49980d4641fe5271fa1f0c",
           "e02afc224c47668004fb0a3dc59b05128b7ebe9cf91dc724421972b57b06af9b"),
    "v9": ("1be16e9a99ba77cbc2e98f854be2aef5e7bda8022504271a78656ddd32345123",
           "873d5509a84584483ff2c96d91ac8dd44ae4cad0258ef8192060a97cde3ee790"),
    "v10": ("c8f02ad4d2849ecdeb146bccb2e2c7199a1562abd3a81e5e6d39d6383669fa69",
            "e1ab709af162034b3557d4ce57f310b4f0c3752a6e6bf000953ce9bd573d7046"),
}
NAMES = ("native_mission_worker.py", "native_generation_worker.py")


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return checksum(canonical(value))


def old_receipt(archive, state, version, mode, packet, entry_sha=None):
    base, wrapper = PINS[version]
    bundle = archive / "by-sha256" / base
    for name, pin in zip(NAMES, (base, wrapper)):
        path = bundle / name
        if path.is_symlink() or checksum(path.read_bytes()) != pin:
            raise ValueError("worker archive digest mismatch")
    if not isinstance(packet, dict) or set(packet) != {"mission","attempt","binding","payload"}:
        raise ValueError("invalid frozen packet")
    folder = state / digest([packet["mission"],packet["attempt"]])

    def read(name):
        path = folder / name
        if path.is_symlink() or folder.is_symlink():
            raise ValueError("unexpected state link")
        return json.loads(path.read_bytes())

    if canonical(read("packet.json")) != canonical(packet):
        raise ValueError("packet differs from admitted input")
    result = read("progress.json")
    expected = {k:packet[k] for k in ("mission","attempt","binding")}
    expected.update(session_id="hm-"+digest(list(expected.values())), payload_hash=digest(packet["payload"]),
                    hostname=platform.node(),
                    fingerprint=digest(packet if version == "v1" else [packet,mode]))
    if any(result.get(k) != v for k,v in expected.items()) or result.get("status") not in ("completed","failed"):
        raise ValueError("no matching original terminal receipt")
    allowed = {base} if mode == "public_research" else {wrapper} if version == "v1" else {base, wrapper}
    if result.get("source_sha256") not in allowed or (entry_sha and result["source_sha256"] != entry_sha):
        raise ValueError("active entry differs from historical source digest")
    if version != "v1" and result.get("mode") != mode:
        raise ValueError("worker mode differs from receipt")
    if (folder/"provider.json").exists():
        journal = read("provider.json")
        if result.get("provider_requests") is not None and result["provider_requests"] != journal:
            raise ValueError("stored provider journal differs from terminal envelope")
        result["provider_requests"] = journal
    return {**result,"receipt_replay":True}


def main():
    reader = argparse.ArgumentParser(description=__doc__)
    reader.add_argument("--archive",type=Path,required=True)
    reader.add_argument("--state",type=Path,required=True)
    reader.add_argument("--version",choices=PINS,required=True)
    reader.add_argument("--entry-sha",help="require this exact historical entry digest")
    reader.add_argument("--mode",choices=("closed","public_research"),required=True)
    args = reader.parse_args()
    raw = sys.stdin.buffer.read(512*1024+1)
    if len(raw) > 512*1024:
        raise ValueError("packet too large")
    result = old_receipt(args.archive, args.state, args.version, args.mode, json.loads(raw), args.entry_sha)
    sys.stdout.buffer.write(canonical(result)+b"\n")


if __name__ == "__main__":
    main()
