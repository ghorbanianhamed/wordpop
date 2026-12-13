"""Natural-sounding voices, generated on the server with Azure AI Speech (neural voices).

Four English voices - American and Canadian, a woman and a man. Each clip is generated once
and stored in the database (TtsClip), so repeat listens are instant and cost nothing.
Without AZURE_SPEECH_KEY the feature is off and the app falls back to the phone's own voices.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from xml.sax.saxutils import escape, quoteattr

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import TtsClip
from .pronunciation import LATIN_LANGS, segments

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Voice:
    id: str
    azure_name: str
    lang: str
    label: str
    accent: str
    gender: str


VOICES = {
    v.id: v
    for v in (
        Voice("ca-female", "en-CA-ClaraNeural", "en-CA", "Clara", "Canadian", "woman"),
        Voice("ca-male", "en-CA-LiamNeural", "en-CA", "Liam", "Canadian", "man"),
        Voice("us-female", "en-US-AvaNeural", "en-US", "Ava", "American", "woman"),
        Voice("us-male", "en-US-AndrewNeural", "en-US", "Andrew", "American", "man"),
    )
}
# Natural voices for the other languages an entry may contain, as (woman, man) - the one
# matching the chosen English voice is used. A mixed entry (e.g. an English phrase with its
# translation) is read as one recording that switches voice for each language.
LANG_VOICES = {
    "fr-FR": ("fr-FR-DeniseNeural", "fr-FR-HenriNeural"),
    "es-ES": ("es-ES-ElviraNeural", "es-ES-AlvaroNeural"),
    "de-DE": ("de-DE-KatjaNeural", "de-DE-ConradNeural"),
    "it-IT": ("it-IT-ElsaNeural", "it-IT-DiegoNeural"),
    "pt-PT": ("pt-PT-RaquelNeural", "pt-PT-DuarteNeural"),
    "nl-NL": ("nl-NL-ColetteNeural", "nl-NL-MaartenNeural"),
    "tr-TR": ("tr-TR-EmelNeural", "tr-TR-AhmetNeural"),
    "zh-CN": ("zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural"),
    "ja-JP": ("ja-JP-NanamiNeural", "ja-JP-KeitaNeural"),
    "ko-KR": ("ko-KR-SunHiNeural", "ko-KR-InJoonNeural"),
    "hi-IN": ("hi-IN-SwaraNeural", "hi-IN-MadhurNeural"),
    "ar-SA": ("ar-SA-ZariyahNeural", "ar-SA-HamedNeural"),
    "fa-IR": ("fa-IR-DilaraNeural", "fa-IR-FaridNeural"),
    "he-IL": ("he-IL-HilaNeural", "he-IL-AvriNeural"),
    "ru-RU": ("ru-RU-SvetlanaNeural", "ru-RU-DmitryNeural"),
    "el-GR": ("el-GR-AthinaNeural", "el-GR-NestorasNeural"),
    "th-TH": ("th-TH-PremwadeeNeural", "th-TH-NiwatNeural"),
}
DEFAULT_VOICE = "ca-female"
# The sample in Settings is always free, so everyone can hear what the voices sound like.
SAMPLE_TEXT = "Hi! This is how your words will sound."
MAX_CHARS = 600


class TtsError(Exception):
    pass


def enabled() -> bool:
    s = get_settings()
    return bool(s.azure_speech_key and s.azure_speech_region)


def clip_key(voice_id: str, text: str) -> str:
    return hashlib.sha256(f"{voice_id}\n{text}".encode()).hexdigest()


def voice_plan(voice: Voice, text: str, lang: str = "en-US") -> list[tuple[str, str, str]]:
    """Which Azure voice reads which part: [(azure voice, language, text), ...].
    Raises TtsError if a part is in a language without a natural voice."""
    # `lang` only says which language Latin letters are in (e.g. French); an entry whose main
    # language is Persian or Chinese still has its English words read in English.
    latin = lang if lang.startswith("en") or lang in LATIN_LANGS else "en-US"
    plan: list[tuple[str, str, str]] = []
    for part_lang, chunk in segments(text, latin):
        if part_lang.startswith("en"):
            name, part_lang = voice.azure_name, voice.lang
        elif part_lang in LANG_VOICES:
            name = LANG_VOICES[part_lang][0 if voice.gender == "woman" else 1]
        else:
            raise TtsError(f"no natural voice for {part_lang}")
        if plan and plan[-1][0] == name:
            plan[-1] = (name, part_lang, plan[-1][2] + chunk)
        else:
            plan.append((name, part_lang, chunk))
    return plan


def ssml_for(voice: Voice, text: str, lang: str = "en-US") -> str:
    parts = "".join(
        f"<voice name={quoteattr(name)}><lang xml:lang={quoteattr(part_lang)}>"
        f"<prosody rate='-5%'>{escape(chunk)}</prosody></lang></voice>"
        for name, part_lang, chunk in voice_plan(voice, text, lang)
    )
    ns = "http://www.w3.org/2001/10/synthesis"
    head = f"<speak version='1.0' xmlns='{ns}' xml:lang={quoteattr(voice.lang)}>"
    return f"{head}{parts}</speak>"


def synthesize(voice: Voice, text: str, lang: str = "en-US") -> bytes:
    """Call Azure and return MP3 bytes."""
    s = get_settings()
    ssml = ssml_for(voice, text, lang)
    try:
        r = httpx.post(
            f"https://{s.azure_speech_region}.tts.speech.microsoft.com/cognitiveservices/v1",
            content=ssml.encode(),
            headers={
                "Ocp-Apim-Subscription-Key": s.azure_speech_key,
                "Content-Type": "application/ssml+xml",
                "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
                "User-Agent": "WordPop",
            },
            timeout=15,
        )
    except httpx.HTTPError as exc:
        raise TtsError(f"speech service unreachable: {exc}") from exc
    if r.status_code != 200 or not r.content:
        raise TtsError(f"speech service answered {r.status_code}")
    return r.content


# Tests replace this to avoid real network calls.
_synthesize = synthesize


def get_clip(
    db: Session, voice_id: str, text: str, user_id: int | None = None, lang: str = "en-US"
) -> bytes:
    """Return the recording for this text, generating (and storing) it the first time."""
    voice = VOICES[voice_id]
    voice_plan(voice, text, lang)  # every part must have a natural voice (raises TtsError)
    # English keeps its old cache key; another language for Latin text gets its own.
    key = clip_key(voice_id, text if lang.startswith("en") else f"{lang}|{text}")
    clip = db.get(TtsClip, key)
    if clip:
        return clip.audio

    limit = get_settings().tts_daily_limit
    since = datetime.now(UTC) - timedelta(days=1)
    made_today = db.scalar(
        select(func.count()).select_from(TtsClip)
        .where(TtsClip.created_by == user_id, TtsClip.created_at >= since)
    )
    if user_id is not None and made_today >= limit:
        raise TtsError("daily limit reached")

    audio = _synthesize(voice, text, lang)
    db.add(TtsClip(key=key, voice=voice_id, audio=audio, created_by=user_id))
    db.commit()
    return audio
