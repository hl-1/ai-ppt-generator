import asyncio
import hashlib
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.infrastructure.storage.media import MEDIA_PREFIX, load_image

router = APIRouter(prefix="/media", tags=["media"])

CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


@router.get("/{key:path}")
@router.head("/{key:path}")
async def get_media(key: str, request: Request) -> Response:
    # 不鉴权：<img> 标签无法携带 Authorization 头；键包含随机 UUID 不可枚举，
    # 且端点只暴露 media/ 前缀，用户上传的原始文档存在 uploads/ 前缀下不受影响。
    if not key.startswith(MEDIA_PREFIX):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="资源不存在")

    try:
        data = await asyncio.to_thread(load_image, key)
    except FileNotFoundError as error:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="资源不存在") from error

    extension = PurePosixPath(key).suffix.lower()
    media_type = CONTENT_TYPES.get(extension, "application/octet-stream")
    etag = '"' + hashlib.sha256(data).hexdigest() + '"'
    headers = {"Cache-Control": "public, max-age=31536000, immutable", "ETag": etag}
    tags = {
        tag.strip().removeprefix("W/")
        for tag in request.headers.get("if-none-match", "").split(",")
    }
    if etag in tags or "*" in tags:
        return Response(status_code=304, headers=headers)
    return Response(
        content=b"" if request.method == "HEAD" else data,
        media_type=media_type,
        headers={**headers, "Content-Length": str(len(data))},
    )
