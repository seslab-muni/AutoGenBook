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


@pytest.mark.parametrize(("given", "expected"), [(None, "1"), ("", "1"), (" ", "1"), ("0", "1"), ("abc", "1"), ("2", "2")])
def test_limit_native_threads_keeps_an_explicit_value(monkeypatch: pytest.MonkeyPatch, given: str | None, expected: str) -> None:
    if given is None:
        monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    else:
        monkeypatch.setenv("OMP_NUM_THREADS", given)
    limit_native_threads()
    assert os.environ["OMP_NUM_THREADS"] == expected


@pytest.mark.parametrize("entry", [["-m", "engine"], ["run_engine.py"], ["-m", "engine.outline"]])
def test_entry_points_cap_the_pool_before_numpy_loads(entry: list[str]) -> None:
    """`python -m engine`, `run_engine.py` (the worker's CLI_ENTRYPOINT) and the
    outline-import child: through the CLI's start (`--help`), the cap is in
    place and nothing has loaded numpy yet."""
    probe = (
        "import atexit, json, os, sys\n"
        "atexit.register(lambda: print(json.dumps({'numpy': 'numpy' in sys.modules, 'omp': os.environ.get('OMP_NUM_THREADS')})))\n"
        "sys.argv = [sys.argv[1], '--help']\n"
        "import runpy\n"
        "if sys.argv[0] == '-m':\n"
        "    sys.argv[0] = os.environ['PROBE_MODULE']\n"
        "    runpy.run_module(sys.argv[0], run_name='__main__', alter_sys=True)\n"
        "else:\n"
        "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    env = {name: value for name, value in os.environ.items() if not name.endswith("_NUM_THREADS")}
    target = entry[0] if len(entry) == 1 else "-m"
    if len(entry) == 2:
        env["PROBE_MODULE"] = entry[1]
    proc = subprocess.run([sys.executable, "-c", probe, target], cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == {"numpy": False, "omp": "1"}
