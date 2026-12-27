"""The `figures` source job (issue #187): mine a source's pictures, charts and
diagrams at upload time, so users can see, re-caption and exclude them before
a run, and runs reuse them instead of mining again.

A thin adapter over `python -m engine.figures`, run as a subprocess (the
miner parses untrusted PDF/Office/image files) with an address-space limit
(`FIGURES_MINE_MEMORY_MB`) and a wall-clock limit (`FIGURES_MINE_TIMEOUT_S`).
The file is staged as `<tmp>/<source uuid>/<file name>` with `--root <tmp>`,
the layout a run's `kb/` has, so figure ids are the ids runs use.

Each image and a 320 px JPEG thumbnail go to object storage under
`figures/<project>/<source>/`, named by the image's hash (an attempt that is
repeated uploads nothing twice); then `merge_mined` updates the rows.

Descriptions (`--describe`, the vision role) are asked for only when a vision
model is configured and an LLM key usable for the job's payer
(`SourceJobContext.payer`) exists under `LLM_KEY_POLICY` - the payer's own key,
else (policy `optional`) the deployment's; with policy `required` and no usable
key of the payer's, the figures are mined without descriptions (the job's
`reason` says so, issue #481) and the engine describes them during a run, with
the key of whoever starts it.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import re
import signal
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from engine.figures.mine import SourceFigures, supported

from api.application.figures import content_type_for, merge_mined
from api.application.source_jobs import (
    NO_LLM_KEY_REASON,
    PermanentSourceJobError,
    SourceJobContext,
    SourceJobError,
)
from api.core.secrets import LlmKeyCipher, LlmKeyDecryptError
from api.domain.models import File, Source
from api.infrastructure.cli.book_command import engine_env
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository

logger = logging.getLogger(__name__)

KIND = "figures"
THUMB_SIDE = 320
_UNSUPPORTED_EXIT = 2  # `engine.figures` exit code for a file it cannot mine
_STDERR_LOG_CHARS = 2000
# A traceback's last line: the job's error names the exception's class (the text itself can
# carry URLs, query strings or file contents; it is in the log).
_EXCEPTION_LINE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception))\b")
# numpy's OpenBLAS could not allocate its thread buffers under the address-space limit.
_NATIVE_OUT_OF_MEMORY = "Memory allocation still failed"
_STDOUT_KEEP_BYTES = 64 * 1024  # the summary is the last line
# The job's `note` when the payer has no usable LLM key: a run describes the figures instead.
NO_KEY_NOTE = "not described yet: no usable LLM API key; a run describes them"


@dataclass(frozen=True)
class _DescribeKey:
    """Whether figures may be described, and with which key (None: the
    deployment's, as the subprocess environment already carries it)."""

    allowed: bool
    api_key: str | None = None


class FiguresJob:
    kind = KIND

    def applies_to(self, source: Source, file: File) -> bool:
        return supported(Path(file.filename))

    async def run(self, ctx: SourceJobContext) -> Mapping[str, Any]:
        key = await self._describe_key(ctx)
        env = engine_env(ctx.settings, llm_api_key=key.api_key)
        vision = bool(env.get("AUTOGENBOOK_VISION_MODEL", "").strip())
        describe = key.allowed and vision
        if not describe:
            # The miner parses untrusted files: without descriptions it needs
            # no credentials, so it gets none.
            env = {name: value for name, value in env.items() if not name.endswith("_API_KEY")}
        with tempfile.TemporaryDirectory(prefix="figures-") as tmp:
            root = Path(tmp) / "kb"
            path = root / str(ctx.source.id) / ctx.file.filename
            out = Path(tmp) / "out"
            await self._download(ctx, path)
            await self._mine(ctx, path, root, out, env, describe=describe)
            mined = await ctx.run_sync(SourceFigures.load, out)
            if mined is None:
                raise SourceJobError("figure mining produced no result")
            storage_keys = await self._upload(ctx, mined)
        async with ctx.session() as session:
            repository = SqlAlchemySourceFigureRepository(session)
            existing = await repository.list_for_sync(ctx.source.id)
            rows = merge_mined(
                existing,
                mined,
                project_id=ctx.project_id,
                source_id=ctx.source.id,
                storage_keys=storage_keys,
                now=datetime.now(timezone.utc),
            )
            await repository.save_many(rows)
        kept = sum(1 for row in rows if row.deleted_at is None and not row.excluded)
        result: dict[str, Any] = {"figures": len(mined.figures), "kept": kept}
        if vision and not key.allowed and mined.figures:
            # Shown on the source (issue #481): its figures wait for a run to be described.
            result |= {"reason": NO_LLM_KEY_REASON, "note": NO_KEY_NOTE}
        return result

    async def _describe_key(self, ctx: SourceJobContext) -> _DescribeKey:
        """Mirrors `GenerationService._resolve_user_llm_key` for the person
        the job is for (`SourceJobContext.payer`: whoever uploaded or re-queued
        it, else the owner), except that a missing or broken key turns
        descriptions off instead of failing the job."""
        cipher = LlmKeyCipher.from_settings(ctx.settings)
        if cipher is None:
            return _DescribeKey(allowed=True)
        payer = await ctx.payer()
        encrypted = payer.llm_api_key_encrypted if payer is not None else None
        if not encrypted:
            return _DescribeKey(allowed=ctx.settings.llm_key_policy != "required")
        try:
            return _DescribeKey(allowed=True, api_key=cipher.decrypt(encrypted))
        except LlmKeyDecryptError:
            logger.warning("figures job %s: the payer's LLM key does not decrypt", ctx.job.id)
            return _DescribeKey(allowed=False)

    async def _download(self, ctx: SourceJobContext, path: Path) -> None:
        await ctx.run_sync(path.parent.mkdir, parents=True, exist_ok=True)
        handle = await ctx.run_sync(path.open, "wb")
        try:
            async for chunk in await ctx.storage.open(ctx.file.storage_key):
                await ctx.run_sync(handle.write, chunk)
        finally:
            await ctx.run_sync(handle.close)

    async def _mine(
        self,
        ctx: SourceJobContext,
        path: Path,
        root: Path,
        out: Path,
        env: dict[str, str],
        *,
        describe: bool,
    ) -> dict[str, Any]:
        settings = ctx.settings
        argv = [
            str(settings.cli_python), "-m", "engine.figures", str(path),
            "--out", str(out), "--root", str(root),
            "--max-memory-mb", str(settings.figures_mine_memory_mb),
        ]
        if describe:
            argv.append("--describe")
        # Output goes to files, not pipes: the job waits for the miner to
        # exit, never for EOF, which a process the miner started (LibreOffice)
        # could hold back long after the miner is done.
        stdout_path, stderr_path = out.parent / "miner.stdout", out.parent / "miner.stderr"
        with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(settings.repo_root),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                start_new_session=True,  # its own process group: one kill reaches all it started
            )
        exited = asyncio.ensure_future(process.wait())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + settings.figures_mine_timeout_s
        interval = settings.source_job_stale_s / 4
        try:
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise PermanentSourceJobError(
                        f"figure mining took longer than {settings.figures_mine_timeout_s:g} s"
                    )
                done, _ = await asyncio.wait({exited}, timeout=min(interval, remaining))
                if done:
                    break
                await ctx.heartbeat()
        finally:
            # Always: whatever the miner left running (or the miner itself, on
            # timeout, cancellation or a lost lease) goes with its group.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            if not exited.done():
                exited.cancel()
            await process.wait()
        stdout = await ctx.run_sync(_tail, stdout_path, _STDOUT_KEEP_BYTES)
        error_text = await ctx.run_sync(_tail, stderr_path, _STDERR_LOG_CHARS)
        if process.returncode != 0:
            logger.warning(
                "figures job %s: engine exited %s: %s", ctx.job.id, process.returncode, error_text
            )
            if process.returncode == _UNSUPPORTED_EXIT:
                raise PermanentSourceJobError("figures cannot be mined from this file")
            if (
                "MemoryError" in error_text
                or _NATIVE_OUT_OF_MEMORY in error_text
                or process.returncode == -signal.SIGKILL
            ):
                raise PermanentSourceJobError("the file needs more memory than figure mining may use")
            reason = _exception_name(error_text)
            raise SourceJobError(f"figure mining failed ({reason})" if reason else "figure mining failed")
        return _summary(stdout, ctx)

    async def _upload(
        self, ctx: SourceJobContext, mined: SourceFigures
    ) -> dict[str, tuple[str, str]]:
        """Upload every figure's image and thumbnail; figure id -> keys."""
        prefix = f"figures/{ctx.project_id}/{ctx.source.id}"
        keys: dict[str, tuple[str, str]] = {}
        for record in mined.figures:
            asset = mined.directory / record.asset
            stem = record.sha256[:32]
            image_key = f"{prefix}/{stem}{asset.suffix.lower()}"
            thumb_key = f"{prefix}/{stem}.thumb.jpg"
            if not await ctx.storage.exists(image_key):
                handle = await ctx.run_sync(asset.open, "rb")
                try:
                    await ctx.storage.put(image_key, handle, content_type_for(image_key))
                finally:
                    await ctx.run_sync(handle.close)
            if not await ctx.storage.exists(thumb_key):
                thumb = await ctx.run_sync(thumbnail_jpeg, asset)
                await ctx.storage.put(thumb_key, io.BytesIO(thumb), "image/jpeg", len(thumb))
            keys[record.id] = (image_key, thumb_key)
            await ctx.heartbeat()
        return keys


def thumbnail_jpeg(path: Path, side: int = THUMB_SIDE) -> bytes:
    """A JPEG no larger than `side` on its long edge; transparency on white."""
    from PIL import Image

    with Image.open(path) as image:
        image.thumbnail((side, side))
        if image.mode in ("RGBA", "LA", "P"):
            rgba = image.convert("RGBA")
            picture = Image.new("RGB", rgba.size, "white")
            picture.paste(rgba, mask=rgba.getchannel("A"))
        else:
            picture = image.convert("RGB")
    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG", quality=80, optimize=True)
    return buffer.getvalue()


def _exception_name(text: str) -> str:
    """The class of the exception the miner died of, when its stderr ends
    with a traceback; "" otherwise."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    match = _EXCEPTION_LINE.match(lines[-1]) if lines else None
    return match.group(1) if match else ""


def _tail(path: Path, size: int) -> str:
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - size))
        return handle.read().decode("utf-8", errors="replace")


def _summary(stdout: str, ctx: SourceJobContext) -> dict[str, Any]:
    lines = [line for line in stdout.splitlines() if line.strip()]
    try:
        summary = json.loads(lines[-1]) if lines else {}
    except ValueError:
        summary = {}
    for warning in summary.get("warnings") or []:
        logger.info("figures job %s: %s", ctx.job.id, warning)
    return summary if isinstance(summary, dict) else {}
