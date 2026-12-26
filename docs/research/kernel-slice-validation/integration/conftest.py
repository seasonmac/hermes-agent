"""Locate the standalone collaboration runtime when testing this two-checkout integration."""
from pathlib import Path
import sys

runtime = Path(__file__).resolve().parents[5] / "collaboration-runtime" / "src"
if (runtime / "collab_runtime" / "__init__.py").is_file():
    sys.path.insert(0, str(runtime))
