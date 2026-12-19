"""PPTX/DOCX rendered to PDF by LibreOffice, so charts, SmartArt and drawn
diagrams (vector content python-pptx/python-docx cannot draw) are mined like
any PDF figure.

Optional: without a `soffice`/`libreoffice` binary (a laptop running the bare
CLI) the miner falls back to the embedded pictures. LibreOffice runs as a
subprocess with its own throw-away profile (parallel conversions never share
one), a memory limit and a timeout; its output is a plain PDF that the PDF
miner reads page by page as usual.
"""

from __future__ import annotations

import os
import resource
import shutil
import subprocess
import tempfile
from pathlib import Path

TIMEOUT_S = 180
MEMORY_LIMIT_BYTES = 3 * 1024**3


class OfficeRenderError(RuntimeError):
    pass


def soffice() -> str | None:
    """The LibreOffice binary, or None (`AUTOGENBOOK_SOFFICE` overrides; set
    it to an empty string to turn rendering off)."""
    configured = os.environ.get("AUTOGENBOOK_SOFFICE")
    if configured is not None:
        return shutil.which(configured) if configured.strip() else None
    return shutil.which("soffice") or shutil.which("libreoffice")


def _limit_memory() -> None:  # pragma: no cover - runs in the child process
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))


def render_to_pdf(path: Path, out_dir: Path, *, binary: str, timeout_s: int = TIMEOUT_S) -> Path:
    """Convert `path` to `out_dir/<stem>.pdf`; raise `OfficeRenderError` when
    LibreOffice fails, times out or writes nothing."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="engine-soffice-") as profile:
        args = [
            binary, f"-env:UserInstallation=file://{profile}", "--headless", "--norestore", "--nolockcheck",
            "--convert-to", "pdf", "--outdir", str(out_dir), str(path),
        ]
        try:
            proc = subprocess.run(
                args, capture_output=True, text=True, timeout=timeout_s, check=False, preexec_fn=_limit_memory,
                env={**os.environ, "HOME": profile},
            )
        except subprocess.TimeoutExpired as exc:
            raise OfficeRenderError(f"LibreOffice did not finish within {timeout_s} s") from exc
        except OSError as exc:
            raise OfficeRenderError(f"LibreOffice could not be started ({exc})") from exc
    pdf = out_dir / f"{path.stem}.pdf"
    if proc.returncode != 0 or not pdf.is_file() or pdf.stat().st_size == 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["no output"]
        raise OfficeRenderError(f"LibreOffice could not convert {path.name}: {detail[0][:200]}")
    return pdf
