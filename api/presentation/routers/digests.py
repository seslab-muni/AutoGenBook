"""Chapter digests and the glossary (issue #449): a chapter's summary and key terms, their
history, and the book's glossary built from the key terms."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.access import Capability, ProjectAccess
from api.application.digests import DigestService, DigestView
from api.core.db import get_session
from api.domain.models import ChapterDigestVersion as DigestVersionModel
from api.infrastructure.db.digest_repository import SqlAlchemyDigestRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.presentation.access import project_rule
from api.presentation.schemas.digests import (
    ChapterDigest,
    ChapterDigestList,
    ChapterDigestUpdate,
    ChapterDigestVersion,
    ChapterDigestVersions,
    DigestChecks,
    DigestRestore,
    DigestTerm,
    Glossary,
    GlossaryEntry,
    GlossaryPointer,
    GlossarySense,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["digests"])


def get_digest_service(session: AsyncSession = Depends(get_session)) -> DigestService:
    return DigestService(
        SqlAlchemyDigestRepository(session), SqlAlchemyOutlineRepository(session), SqlAlchemyProjectRepository(session)
    )


def _terms(terms: list[dict]) -> list[DigestTerm]:
    return [
        DigestTerm(term=str(t.get("term") or ""), definition=str(t.get("definition") or ""),
                   node_id=uuid.UUID(str(t["nodeId"])) if t.get("nodeId") else None, support=str(t.get("support") or ""))
        for t in terms
    ]


def digest_out(view: DigestView) -> ChapterDigest:
    digest = view.digest
    stats = digest.checks.get("stats") if isinstance(digest.checks.get("stats"), dict) else {}
    return ChapterDigest(
        node_id=digest.node_id, summary=digest.summary, terms=_terms(digest.terms), origin=digest.origin.value,
        drafted=view.drafted, stale=view.stale, edited_by=digest.edited_by_name, edited_at=digest.edited_at,
        run_id=digest.run_id, checks=DigestChecks(stats=stats), content_hash=view.content_hash,
        updated_at=digest.updated_at,
    )


def _version_out(version: DigestVersionModel) -> ChapterDigestVersion:
    return ChapterDigestVersion(
        id=version.id, kind=version.kind.value, origin=version.origin.value, summary=version.summary,
        terms=_terms(version.terms), author=version.author_name, run_id=version.run_id,
        created_at=version.created_at, updated_at=version.updated_at,
    )


@router.get("/digests", response_model=ChapterDigestList)
async def list_digests(
    project_id: uuid.UUID,
    service: DigestService = Depends(get_digest_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> ChapterDigestList:
    """Every chapter's summary and key terms, in book order (a chapter without one is left out)."""
    return ChapterDigestList(items=[digest_out(v) for v in await service.list(project_id)])


@router.put("/digests/{node_id}", response_model=ChapterDigest)
async def save_digest(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    body: ChapterDigestUpdate,
    service: DigestService = Depends(get_digest_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> ChapterDigest:
    """A person's summary and key terms of a chapter (`nodeId`, a top-level node): its origin
    becomes `person`, a run never replaces it again (only a `digest` run someone starts does).
    409 `content_conflict` when `expectedContentHash` is not the stored one; 409 `not_a_chapter`."""
    view = await service.save(
        project_id, node_id, summary=body.summary,
        terms=[{"term": t.term, "definition": t.definition, "nodeId": str(t.node_id) if t.node_id else None} for t in body.terms],
        expected_hash=body.expected_content_hash, edit_session=body.edit_session, author_id=access.user.id,
    )
    return digest_out(view)


@router.get("/digests/{node_id}/versions", response_model=ChapterDigestVersions)
async def list_digest_versions(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    service: DigestService = Depends(get_digest_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> ChapterDigestVersions:
    """The chapter digest's texts, newest first: drafted by runs, saved by people, restored."""
    return ChapterDigestVersions(items=[_version_out(v) for v in await service.history(project_id, node_id)])


@router.post("/digests/{node_id}/versions/{version_id}/restore", response_model=ChapterDigest)
async def restore_digest_version(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    version_id: uuid.UUID,
    body: DigestRestore,
    service: DigestService = Depends(get_digest_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> ChapterDigest:
    """Make an earlier text the digest's again, with the origin it had; recorded as a `restore`."""
    view = await service.restore(
        project_id, node_id, version_id, expected_hash=body.expected_content_hash, author_id=access.user.id
    )
    return digest_out(view)


@router.get("/glossary", response_model=Glossary)
async def glossary(
    project_id: uuid.UUID,
    service: DigestService = Depends(get_digest_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> Glossary:
    """The glossary an export prints, from every chapter's key terms, in the book language's
    alphabetical order. A term with more than one sense is defined differently by chapters."""
    language, items = await service.glossary(project_id)
    return Glossary(
        language=language,
        entries=[
            GlossaryEntry(
                term=item.term, conflict=item.conflict,
                senses=[
                    GlossarySense(
                        definition=sense.definition,
                        sections=[GlossaryPointer(node_id=uuid.UUID(n), chapter_id=uuid.UUID(c)) for n, c in sense.sections],
                        chapter_ids=[uuid.UUID(c) for c in sense.chapters],
                    )
                    for sense in item.senses
                ],
            )
            for item in items
        ],
    )
