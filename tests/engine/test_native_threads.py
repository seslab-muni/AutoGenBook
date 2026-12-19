"""Engine processes cap the native (OpenBLAS/OpenMP) thread pools before numpy
loads, unless the deployment set a size (`engine.process.limit_native_threads`).
The figure miner's end-to-end check is in test_figures_mining.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from engine.process import limit_native_threads

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(("given", "expected"), [(None, "1"), ("", "1"), (" ", "1"), ("2", "2")])
def test_limit_native_threads_keeps_an_explicit_value(monkeypatch: pytest.MonkeyPatch, given: str | None, expected: str) -> None:
    if given is None:
        monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    else:
        monkeypatch.setenv("OMP_NUM_THREADS", given)
    limit_native_threads()
    assert os.environ["OMP_NUM_THREADS"] == expected


@pytest.mark.parametrize("entry", ["module", "shim"])
def test_run_entry_points_cap_the_pool_before_numpy_loads(entry: str) -> None:
    """`python -m engine` and `run_engine.py` (the worker's CLI_ENTRYPOINT):
    the cap is in place, and numpy not yet loaded, once the CLI starts."""
    start = (
        "runpy.run_module('engine', run_name='__main__', alter_sys=True)"
        if entry == "module"
        else "runpy.run_path('run_engine.py', run_name='__main__')"
    )
    probe = (
        "import json, os, runpy, sys\n"
        "import engine.cli\n"
        "def main():\n"
        "    print(json.dumps({'numpy': 'numpy' in sys.modules, 'omp': os.environ.get('OMP_NUM_THREADS')}))\n"
        "    return 0\n"
        "engine.cli.main = main\n"
        "try:\n"
        f"    {start}\n"
        "except SystemExit as stop:\n"
        "    assert stop.code == 0\n"
    )
    env = {name: value for name, value in os.environ.items() if not name.endswith("_NUM_THREADS")}
    proc = subprocess.run([sys.executable, "-c", probe], cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, env=env, check=True)
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == {"numpy": False, "omp": "1"}
