"""Hardening of the engine's own processes (issue #234)."""

from __future__ import annotations

import ctypes
import sys

_PR_SET_DUMPABLE = 4


def hide_environment() -> None:
    """Make this process non-dumpable, so its `/proc/<pid>/environ` - API keys, database and
    object-store credentials - can be read by root only, not by a child running as the same
    user on third-party content (LuaLaTeX building a document, LibreOffice converting an upload).
    Children start dumpable again but get a clean environment of their own. Linux only."""
    if not sys.platform.startswith("linux"):
        return
    try:
        ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)
    except (OSError, AttributeError):  # pragma: no cover - no libc prctl
        pass
