"""Pictures for entries: upload (the browser has already resized it), view and remove.

Only the entry's owner can see its picture. The body of an upload is the image itself
(image/jpeg, image/png or image/webp), checked against the file's real signature.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import User, Word, WordImage
from ..security import get_current_user

router = APIRouter(prefix="/api/words", tags=["pictures"])

ALLOWED = {"image/jpeg", "image/png", "image/webp"}


def _own_word(db: Session, user: User, word_id: int) -> Word:
    word = db.get(Word, word_id)
    if not word or word.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Word not found")
    return word


def sniff(data: bytes) -> str | None:
    """The image type from the file's first bytes (never trust the name or header alone)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def _read_limited(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "That picture is too big")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "That picture is too big")
    return bytes(body)


@router.put("/{word_id}/image", status_code=status.HTTP_200_OK)
async def put_image(
    word_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    s = get_settings()
    word = _own_word(db, user, word_id)
    data = await _read_limited(request, s.image_max_bytes)
    mime = sniff(data)
    if not data or mime not in ALLOWED:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Please choose a JPEG, PNG or WebP picture"
        )

    if word.image is None:
        count = db.scalar(select(func.count()).select_from(WordImage).where(WordImage.user_id == user.id))
        if count >= s.images_per_user:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "You've reached the number of pictures you can keep"
            )
        word.image = WordImage(user_id=user.id, mime=mime, data=data, size=len(data))
    else:
        word.image.mime, word.image.data, word.image.size = mime, data, len(data)
    now = datetime.now(UTC)
    word.image.updated_at = now
    word.image_updated_at = now
    db.commit()
    return {"image_updated_at": now.isoformat(), "size": len(data)}


@router.get("/{word_id}/image")
def get_image(word_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    word = _own_word(db, user, word_id)
    if word.image is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No picture")
    return Response(
        word.image.data,
        media_type=word.image.mime,
        headers={
            # The address carries a version (?v=…), so the browser can keep it until it changes.
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.delete("/{word_id}/image", status_code=status.HTTP_204_NO_CONTENT)
def delete_image(word_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    word = _own_word(db, user, word_id)
    if word.image is not None:
        word.image = None
    word.image_updated_at = None
    db.commit()
