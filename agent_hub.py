#!/usr/bin/env python3
"""Compatibility entrypoint shim for AgentHub Core (`src/agenthub`)."""
from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

_BASE = Path(__file__).resolve().parent
for _candidate in (_BASE, _BASE / "src"):
    if (_candidate / "agenthub").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

import agenthub as _pkg  # noqa: E402
from agenthub import *  # noqa: E402, F403
from agenthub.cli import main  # noqa: E402

_PATCH_TARGETS: dict[str, str] = {
    "record": "agenthub.db",
    "git": "agenthub.git_ops",
    "git_ok": "agenthub.git_ops",
    "changed_paths": "agenthub.git_ops",
    "diff_stats": "agenthub.git_ops",
    "verify_merge_strategy": "agenthub.git_ops",
    "load_config": "agenthub.config",
    "config_path": "agenthub.config",
}


class _CompatModule(types.ModuleType):
    def __setattr__(self, name: str, value: Any) -> None:
        target = _PATCH_TARGETS.get(name)
        if target and target in sys.modules:
            setattr(sys.modules[target], name, value)
        super().__setattr__(name, value)


if __name__ in sys.modules:
    sys.modules[__name__].__class__ = _CompatModule

__all__ = list(_pkg.__all__)

if __name__ == "__main__":
    main()
