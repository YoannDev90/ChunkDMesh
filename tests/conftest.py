"""Shared test configuration."""

import sys
from pathlib import Path

_root = Path(__file__).resolve().parent.parent
for _name in ("server", "client"):
    _path = str(_root / _name)
    if _path not in sys.path:
        sys.path.insert(0, _path)
