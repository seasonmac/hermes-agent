"""Closed-mode compatibility entry, bound to the exact v10 native-worker implementation."""
from hashlib import sha256
from pathlib import Path
import sys
from types import ModuleType

BASE_SHA = "c8f02ad4d2849ecdeb146bccb2e2c7199a1562abd3a81e5e6d39d6383669fa69"

if __name__ == "__main__":
    path = Path(__file__).resolve()
    base = path.with_name("native_mission_worker.py")
    source = base.read_bytes()
    if sha256(source).hexdigest() != BASE_SHA:
        raise RuntimeError("incorrect native worker dependency")
    worker = ModuleType("pinned_mission_worker")
    worker.__file__ = str(base)
    exec(compile(source, str(base), "exec"), worker.__dict__)
    worker.SCRIPT = path
    if "--closed" not in sys.argv:
        sys.argv.append("--closed")
    worker.main()
