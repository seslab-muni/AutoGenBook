"""Outline import preview (issue #185): pasted text or an uploaded file ->
a draft tree diffed against the project's current outline. Nothing is
written; the client edits the draft and commits it with `PUT /outline`.

Parsing and diffing are the engine's (`engine.outline.parse_text` /
`parse_file` / `merge`); this module only fetches the file, runs the CPU
work off the event loop and maps engine errors to HTTP ones.
"""

from __future__ import annotations

import asyncio
import json
import resource
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePath

from starlette.concurrency import run_in_threadpool

from api.application.files import FileService
from api.application.outline import OutlineService
from api.core.errors import NotFound, PayloadTooLarge, UnsupportedMediaType, ValidationFailed
from api.core.settings import Settings
from api.domain.models import Run, RunKind, RunStatus
from api.domain.outline import OutlineTree, build_tree
from api.infrastructure.cli.book_command import OUT_DIRNAME
from engine.outline import SUPPORTED_EXTS, DraftNode, ExistingNode, MergedNode, ParseResult, merge, parse_text


@dataclass
class OutlineProposal:
    """A `plan` run's proposal so far: chapters appear first, each chapter's
    sections as they are planned; `nodes` is empty until the first lands."""

    status: RunStatus
    error: str | None
    nodes: list[MergedNode]
    version: int


@dataclass
class OutlineDraft:
    nodes: list[MergedNode]
    warnings: list[str]
    # The outline version the draft was diffed against: `If-Match` for the
    # `PUT /outline` that applies it.
    version: int


class OutlineImportService:
    def __init__(self, outline_service: OutlineService, file_service: FileService, settings: Settings) -> None:
        self._outline = outline_service
        self._files = file_service
        self._max_bytes = settings.outline_import_max_mb * 1024 * 1024
        self._memory_bytes = settings.outline_import_memory_mb * 1024 * 1024
        self._timeout_s = settings.outline_import_timeout_s
        self._repo_root = settings.repo_root

    async def preview(
        self, project_id: uuid.UUID, *, text: str | None = None, file_id: uuid.UUID | None = None
    ) -> OutlineDraft:
        project = await self._outline.project(project_id)
        levels = project.max_outline_levels
        if file_id is not None:
            result = await self._parse_upload(file_id, levels)
        else:
            result = await run_in_threadpool(parse_text, text or "", levels)
        version = (await self._outline.project(project_id)).outline_version
        return OutlineDraft(
            nodes=await self.diff(project_id, result), warnings=list(result.warnings), version=version
        )

    async def proposal(self, project_id: uuid.UUID, run: Run) -> OutlineProposal:
        """`run`'s proposal (its `out/plan.json`, rewritten by the engine as it
        plans) diffed against the current outline, like an import."""
        if run.project_id != project_id:
            # Another project's run answers like one that does not exist (issue #341).
            raise NotFound(f"run {run.id} does not exist")
        if run.kind != RunKind.plan:
            raise NotFound(f"run {run.id} is not an outline proposal of project {project_id}")
        path = Path(run.work_dir) / OUT_DIRNAME / "plan.json"

        def read() -> dict | None:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            return data if isinstance(data, dict) else None

        data = await run_in_threadpool(read)
        if data is None and run.status == RunStatus.succeeded:
            raise NotFound(f"the proposal of run {run.id} is no longer available")
        drafted = [DraftNode.from_json(node) for node in (data or {}).get("nodes") or [] if isinstance(node, dict)]
        version = (await self._outline.project(project_id)).outline_version
        if drafted and run.target_node_id is not None:
            drafted = await self._graft(project_id, run.target_node_id, drafted, (data or {}).get("node"))
        nodes = await self.diff(project_id, ParseResult(nodes=drafted)) if drafted else []
        return OutlineProposal(status=run.status, error=run.error, nodes=nodes, version=version)

    async def _graft(
        self, project_id: uuid.UUID, node_id: uuid.UUID, planned: list[DraftNode], key: str | None
    ) -> list[DraftNode]:
        """A one-node proposal is only that node's new sections: put them
        under the node in the outline as it is now, so edits made elsewhere
        while the proposal ran are not undone by applying it."""
        target: DraftNode | None = None
        if key:
            level = planned
            for part in key.split("-"):
                index = int(part) - 1
                if not 0 <= index < len(level):
                    target = None
                    break
                target = level[index]
                level = target.children
        flat, _total = await self._outline.list(project_id)
        tree = build_tree(flat)  # type: ignore[arg-type]
        found = False

        def convert(entries: list[OutlineTree]) -> list[DraftNode]:
            nonlocal found
            out: list[DraftNode] = []
            for entry in entries:
                node = entry.node
                children = convert(entry.children)
                if node.id == node_id:
                    found = True
                    children = list(target.children) if target is not None else children
                out.append(DraftNode(title=node.title, summary=node.summary, n_pages=node.target_pages, children=children))
            return out

        drafted = convert(tree)
        if not found:
            raise NotFound(f"outline node {node_id} no longer exists")
        return drafted

    async def diff(self, project_id: uuid.UUID, result: ParseResult) -> list[MergedNode]:
        """`result`'s nodes merged over the current outline."""
        flat, _total = await self._outline.list(project_id)
        existing = [
            ExistingNode(
                id=str(node.id),
                parent_id=str(node.parent_id) if node.parent_id else None,
                order_index=node.order_index,
                title=node.title,
                summary=node.summary,
                n_pages=node.target_pages,
            )
            for node in flat  # type: ignore[union-attr]
        ]
        return await run_in_threadpool(merge, result.nodes, existing)

    async def _parse_upload(self, file_id: uuid.UUID, levels: int) -> ParseResult:
        file = await self._files.get(file_id)
        ext = PurePath(file.filename).suffix.lower()
        if ext not in SUPPORTED_EXTS:
            raise UnsupportedMediaType(
                f"{file.filename!r} is not an outline file ({', '.join(SUPPORTED_EXTS)})",
                code="unsupported_outline_file",
            )
        if file.size_bytes > self._max_bytes:
            raise PayloadTooLarge(
                f"{file.filename!r} is larger than {self._max_bytes // (1024 * 1024)} MB",
                code="outline_file_too_large",
            )
        _file, chunks = await self._files.open_content(file_id)
        with tempfile.TemporaryDirectory(prefix="outline-import-") as directory:
            path = Path(directory) / f"upload{ext}"
            handle = await run_in_threadpool(path.open, "wb")
            try:
                async for chunk in chunks:
                    await run_in_threadpool(handle.write, chunk)
            finally:
                await run_in_threadpool(handle.close)
            return await self._parse_in_child(path, levels, file.filename)

    async def _parse_in_child(self, path: Path, levels: int, filename: str) -> ParseResult:
        """`python -m engine.outline` in a child process with an address-space
        and a wall-time limit; its JSON on stdout is the result."""
        memory = self._memory_bytes

        def limit() -> None:  # runs in the child, before exec
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))

        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "engine.outline", str(path), "--max-depth", str(levels),
            cwd=str(self._repo_root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            preexec_fn=limit,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=self._timeout_s)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise ValidationFailed(f"{filename!r} took too long to read", code="unreadable_outline_file") from None
        if process.returncode != 0:
            reason = stderr.decode("utf-8", "replace").strip().splitlines()[-1:] if process.returncode == 2 else []
            raise ValidationFailed(
                reason[0] if reason else f"{filename!r} could not be read as an outline",
                code="unreadable_outline_file",
            )
        payload = json.loads(stdout)
        return ParseResult(
            nodes=[DraftNode.from_json(node) for node in payload["nodes"]],
            warnings=list(payload["warnings"]),
        )
