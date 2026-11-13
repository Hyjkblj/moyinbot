"""Stateless document parsing for authenticated WeCom attachment ingestion."""

import hashlib
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from app.api.routes.bot import BotRoute
from app.services.bot_request_auth import verify_bot_request
from app.services.flow_document_parser import MAX_BYTES, parse_document

router = APIRouter(route_class=BotRoute)


@router.post("/documents/parse")
async def parse_bot_document(
    request: Request,
    service: Annotated[dict[str, str], Depends(verify_bot_request)],
    filename: Annotated[str, Query(min_length=1, max_length=255)],
):
    """Parse signed file bytes without binding, storing or publishing a flow.

    Args:
        request: The authenticated raw document upload.
        service: Channel identity verified over the body and exact query string.
        filename: Original file name, included in the signed request target.

    Returns:
        Bounded evidence blocks, file digest and extraction metadata.

    Raises:
        HTTPException: For unsupported platforms, content or document formats.
    """
    if service["platform"] != "wecom_ai_bot":
        raise HTTPException(403, "此附件解析入口仅用于企业微信智能机器人")
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/octet-stream":
        raise HTTPException(415, "请直接上传文档字节")
    name = PurePosixPath(filename.replace("\\", "/")).name
    if name != filename or any(ord(char) < 32 for char in name):
        raise HTTPException(422, "文件名无效")
    data = await request.body()
    if not data or len(data) > MAX_BYTES:
        raise HTTPException(413, "文档不能为空且不能超过 50 MB")
    sha256 = hashlib.sha256(data).hexdigest()
    try:
        blocks = await run_in_threadpool(
            parse_document, data, {"documentId": "attachment-" + sha256[:24], "fileName": name},
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"fileName": name, "sha256": sha256, "sizeBytes": len(data),
            "blocks": blocks, "textCharacters": sum(len(block["text"]) for block in blocks)}
