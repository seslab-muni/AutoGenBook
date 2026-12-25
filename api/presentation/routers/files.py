from __future__ import annotations

import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, UploadFile
from fastapi import File as FastAPIFile
from fastapi.responses import StreamingResponse
from starlette import status

from api.application.files import FileService
from api.domain.models import FileKind, User
from api.presentation.access import file_rule, signed_in
from api.presentation.deps import get_file_service
from api.presentation.schemas.common import Page
from api.presentation.schemas.files import File as FileSchema

router = APIRouter(prefix="/files", tags=["files"])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=FileSchema)
async def upload_file(
    request: Request,
    file: UploadFile = FastAPIFile(...),
    user: User = Depends(signed_in),
    service: FileService = Depends(get_file_service),
):
    content_length = request.headers.get("content-length")
    return await service.upload(
        file, int(content_length) if content_length else None, uploaded_by=user.id
    )


@router.get("", response_model=Page[FileSchema])
async def list_files(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    kind: FileKind | None = Query(default=None),
    service: FileService = Depends(get_file_service),
    user: User = Depends(signed_in),
):
    """The signed-in user's own uploads (issue #341); `kind=artifact` is
    therefore always empty: run artifacts are listed per run."""
    items, total = await service.list(limit=limit, offset=offset, kind=kind, uploaded_by=user.id)
    return Page[FileSchema](items=items, total=total, limit=limit, offset=offset)


@router.get("/{file_id}", response_model=FileSchema)
async def get_file(
    file_id: uuid.UUID,
    service: FileService = Depends(get_file_service),
    _file: None = Depends(file_rule("read")),
):
    return await service.get(file_id)


@router.get("/{file_id}/content")
async def get_file_content(
    file_id: uuid.UUID,
    service: FileService = Depends(get_file_service),
    _file: None = Depends(file_rule("read")),
):
    file, chunks = await service.open_content(file_id)
    filename = quote(file.filename)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
        "Content-Length": str(file.size_bytes),
        "ETag": f'"{file.sha256}"',
        # `content_type` is whatever the uploader claimed at upload time
        # (`FileService.upload`), echoed straight back here - without this,
        # a browser sniffing the body's actual bytes instead of trusting a
        # mismatched Content-Type is exactly the MIME-sniffing vector this
        # header exists to shut off (issue #59).
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(chunks, media_type=file.content_type, headers=headers)


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(
    file_id: uuid.UUID,
    service: FileService = Depends(get_file_service),
    _file: None = Depends(file_rule("uploader")),
) -> None:
    await service.delete(file_id)
