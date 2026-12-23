"""Lazy runtime proxy to backend.main.

Allows routers, services, security, worker, and scheduler modules to be imported
in any order without circular imports while still observing runtime monkeypatches
applied to `backend.main` during tests.
"""
from __future__ import annotations

import sys
from typing import Any


class _RuntimeProxy:
    def __getattr__(self, name: str) -> Any:
        mod = sys.modules.get("backend.main")
        if mod is None:
            from . import main as mod
        return getattr(mod, name)


rt: Any = _RuntimeProxy()
