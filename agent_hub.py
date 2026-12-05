#!/usr/bin/env python3
"""Compatibility entrypoint shim for AgentHub Core (`src/agenthub`)."""
from __future__ import annotations

import sys
from pathlib import Path

_BASE = Path(__file__).resolve().parent
for _candidate in (_BASE, _BASE / "src"):
    if (_candidate / "agenthub").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

import agenthub as _pkg  # noqa: E402
from agenthub import *  # noqa: E402, F403
from agenthub.cli import main  # noqa: E402

__all__ = list(_pkg.__all__)

if __name__ == "__main__":
    main()
