"""PPTX/DOCX rendered to PDF by LibreOffice, so charts, SmartArt and drawn
diagrams (vector content python-pptx/python-docx cannot draw) are mined like
any PDF figure.

Optional: without a `soffice`/`libreoffice` binary (a laptop running the bare
CLI) the miner falls back to the embedded pictures.

The document is untrusted, so LibreOffice runs
- in its own process group, killed as a whole on timeout or failure (`soffice`
  execs `oosplash`, which forks `soffice.bin`: killing only the first process
  would leave the converter running);
- with a scrubbed environment (no API keys, database or storage credentials);
- with a throw-away profile that disables macros and blocks links to
  untrusted locations, one profile per conversion so parallel conversions
  never share one.
Memory is bounded by the container (an address-space limit breaks
`soffice.bin`, which reserves several GB it never uses, so an inherited soft
limit is lifted for it); time by `TIMEOUT_S`.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

TIMEOUT_S = 180
_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "TZ")
# Hardened user profile: no macros at all, no fetching of linked content from
# untrusted locations.
_PROFILE_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="UseOpenCL" oor:op="fuse"><value>false</value></prop></item>
</oor:items>
"""


class OfficeRenderError(RuntimeError):
    pass


def soffice() -> str | None:
    """The LibreOffice binary, or None (`AUTOGENBOOK_SOFFICE` overrides; set
    it to an empty string to turn rendering off)."""
    configured = os.environ.get("AUTOGENBOOK_SOFFICE")
    if configured is not None:
        return shutil.which(configured) if configured.strip() else None
    return shutil.which("soffice") or shutil.which("libreoffice")


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def render_to_pdf(path: Path, out_dir: Path, *, binary: str, timeout_s: int = TIMEOUT_S) -> Path:
    """Convert `path` to `out_dir/<stem>.pdf`; raise `OfficeRenderError` when
    LibreOffice fails, times out or writes nothing."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="engine-soffice-") as profile:
        user = Path(profile) / "user"
        user.mkdir()
        (user / "registrymodifications.xcu").write_text(_PROFILE_XCU, encoding="utf-8")
        env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ} | {"HOME": profile, "TMPDIR": profile}
        # `soffice.bin` reserves several GB of address space it never uses: a soft
        # address-space limit inherited from the miner's process (`--max-memory-mb`)
        # is lifted for it, up to the hard limit, by the shell that starts it.
        args = [
            "/bin/sh", "-c", 'ulimit -S -v "$(ulimit -H -v)" 2>/dev/null; exec "$0" "$@"',
            binary, f"-env:UserInstallation=file://{profile}", "--headless", "--norestore", "--nolockcheck",
            "--nodefault", "--nologo", "--convert-to", "pdf", "--outdir", str(out_dir), str(path),
        ]
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        except OSError as exc:
            raise OfficeRenderError(f"LibreOffice could not be started ({exc})") from exc
        try:
            output, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise OfficeRenderError(f"LibreOffice did not finish within {timeout_s} s") from exc
        finally:
            _kill_group(proc)  # whatever is left of the group: oosplash's soffice.bin child
    pdf = out_dir / f"{path.stem}.pdf"
    if proc.returncode != 0 or not pdf.is_file() or pdf.stat().st_size == 0:
        lines = (output or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
        raise OfficeRenderError(f"LibreOffice could not convert {path.name}: {lines[0][:200]}")
    return pdf
