"""Tests run from a checkout use the code in src/, installed or not.

The path also goes to PYTHONPATH, for the tests that start the recorder as a child
process (`python -m side_shell.recorder`).
"""

import os
from pathlib import Path
import sys

SRC = str(Path(__file__).resolve().parent.parent / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if SRC not in os.environ.get("PYTHONPATH", "").split(os.pathsep):
    os.environ["PYTHONPATH"] = os.pathsep.join(
        part for part in (SRC, os.environ.get("PYTHONPATH")) if part
    )

# Run from inside a side shell, the tests must not write to that shell's real spool.
os.environ.pop("SIDE_STATE_DIR", None)
