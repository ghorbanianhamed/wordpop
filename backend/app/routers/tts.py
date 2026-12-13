"""Natural voices: the list for Settings, and the recordings themselves."""

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from .. import billing, tts
from ..db import get_db
from ..models import User
from ..security import get_current_user

router = APIRouter(prefix="/api/tts", tags=["voices"])


def chosen_voice(user: User) -> str:
    return user.voice if user.voice == "device" or user.voice in tts.VOICES else tts.DEFAULT_VOICE


@router.get("/voices")
def list_voices(user: User = Depends(get_current_user)):
    return {
        "available": tts.enabled(),
        "languages": ["en", *sorted(tts.LANG_VOICES)],
        "billing": billing.status(user),
        "sample_text": tts.SAMPLE_TEXT,
        "selected": chosen_voice(user),
        "default": tts.DEFAULT_VOICE,
        "voices": [
            {"id": v.id, "label": v.label, "accent": v.accent, "gender": v.gender, "lang": v.lang}
            for v in tts.VOICES.values()
        ],
    }


@router.get("")
def speak(
    text: str = Query(min_length=1, max_length=tts.MAX_CHARS),
    voice: str = tts.DEFAULT_VOICE,
    lang: str = Query("en-US", pattern=r"^[a-z]{2}-[A-Z]{2}$"),  # the entry's language (for Latin text)
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if voice not in tts.VOICES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown voice")
    if not tts.enabled():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Natural voices are not set up")
    text = text.strip()
    try:
        tts.voice_plan(tts.VOICES[voice], text, lang)
    except tts.TtsError as exc:  # a language without a natural voice: the app uses the phone's voice
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "No natural voice for this language"
        ) from exc
    if text != tts.SAMPLE_TEXT and billing.plus_reason(user) is None:
        if billing.start_trial_if_new(user):  # first listen: the free trial begins
            db.commit()
        else:
            raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "Natural voices are part of WordPop Plus")
    try:
        audio = tts.get_clip(db, voice, text, user_id=user.id, lang=lang)
    except tts.TtsError as exc:
        status_code = 429 if "limit" in str(exc) else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(status_code, "Couldn't make the recording right now") from exc
    # The same voice + text always gives the same recording, so the browser may keep it.
    return Response(audio, media_type="audio/mpeg",
                    headers={"Cache-Control": "private, max-age=31536000, immutable"})
