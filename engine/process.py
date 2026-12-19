"""Start-up of the engine's own processes: environment hardening (issue #234)
and native thread pools."""

from __future__ import annotations

import ctypes
import os
import sys

_PR_SET_DUMPABLE = 4


def start_engine_process() -> None:
    """What every engine entry point (`python -m engine`, `run_engine.py`,
    `python -m engine.figures`, `python -m engine.outline`) does first, before
    anything imports numpy."""
    limit_native_threads()
    hide_environment()


def limit_native_threads() -> None:
    """Default `OMP_NUM_THREADS` to 1 unless the deployment set a thread count.

    OpenBLAS (numpy's BLAS, which also falls back to this variable when
    `OPENBLAS_NUM_THREADS` is unset) and OpenMP size their pools by the host's
    CPUs, not the container's CPU quota: on a 128-CPU node a 2-CPU worker gets
    a pool sized for the node, whose per-thread buffers do not even fit the
    figure miner's 2 GB address-space limit. The engine's numpy work is small
    array maths (retrieval scores, figure layout) next to LLM calls, partly
    from several Python threads at once: more native threads buy nothing there
    and oversubscribe the quota. Children (LibreOffice, tesseract) inherit the
    value. Must run before numpy is first imported."""
    value = os.environ.get("OMP_NUM_THREADS", "").strip()
    if not (value.isdigit() and int(value) >= 1):  # unset, or a value the libraries ignore
        os.environ["OMP_NUM_THREADS"] = "1"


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
