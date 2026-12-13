"""Pronunciation help that works offline, for every entry.

- language_of(): a best guess of the entry's language as a BCP-47 tag ("en-US", "zh-CN",
  "fr-FR", ...). The browser's text-to-speech uses it for the Listen button.
- local_phonetic(): an IPA line for English (CMU Pronouncing Dictionary via eng_to_ipa) or
  pinyin with tone marks for Chinese. Used when the online dictionary has nothing - phrases,
  sentences and quotes - so most entries show a pronunciation line.

Both are fast and need no network, so they can run whenever an entry is listed or saved.
"""

import re
import warnings
from collections.abc import Iterable
from functools import lru_cache

# Writing systems that identify the language on their own.
_SCRIPTS = [
    (re.compile(r"[぀-ヿ]"), "ja-JP"),  # Japanese kana (checked before Chinese)
    (re.compile(r"[一-鿿㐀-䶿]"), "zh-CN"),
    (re.compile(r"[가-힯]"), "ko-KR"),
    (re.compile(r"[ऀ-ॿ]"), "hi-IN"),
    (re.compile(r"[؀-ۿ]"), "ar-SA"),
    (re.compile(r"[֐-׿]"), "he-IL"),
    (re.compile(r"[Ѐ-ӿ]"), "ru-RU"),
    (re.compile(r"[Ͱ-Ͽ]"), "el-GR"),
    (re.compile(r"[฀-๿]"), "th-TH"),
]

# Latin-script languages are recognised from the entry's category name,
# e.g. "French Basics", "My Spanish", "Deutsch".
_CATEGORY_HINTS = {
    "fr-FR": ("french", "français", "francais"),
    "es-ES": ("spanish", "español", "espanol"),
    "de-DE": ("german", "deutsch"),
    "it-IT": ("italian", "italiano"),
    "pt-PT": ("portuguese", "português", "portugues"),
    "nl-NL": ("dutch", "nederlands"),
    "tr-TR": ("turkish", "türkçe"),
}

_ENGLISH_WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_ACCENTED = re.compile(r"[À-ÖØ-öø-ÿĀ-ž]")
_MATH = re.compile(r"[=+×÷^√∑∫∞≈≠≤≥²³¹⁰-⁹]")


# Persian is written in Arabic script but has letters Arabic doesn't use (pe, che, zhe, gaf,
# and the Persian forms of kaf and yeh). Any of them means the text is Persian, not Arabic.
_PERSIAN_LETTERS = re.compile("[\u067e\u0686\u0698\u06af\u06a9\u06cc]")


def _arabic_script_lang(text: str) -> str:
    return "fa-IR" if _PERSIAN_LETTERS.search(text) else "ar-SA"


LATIN_LANGS = {"en-US", *_CATEGORY_HINTS}  # languages written in Latin letters


def latin_language(category_names: Iterable[str] = ()) -> str:
    """The language of Latin-script text: from a category name like "French Basics", else English."""
    names = " ".join(category_names).lower()
    for lang, hints in _CATEGORY_HINTS.items():
        if any(h in names for h in hints):
            return lang
    return "en-US"


def language_of(text: str, category_names: Iterable[str] = ()) -> str:
    for pattern, lang in _SCRIPTS:
        if pattern.search(text):
            return _arabic_script_lang(text) if lang == "ar-SA" else lang
    return latin_language(category_names)


# ---------- mixed-language text ----------
# A single entry can mix languages, e.g. an English phrase followed by its translation.
# segments() splits it into runs by writing system so each run can be read by a voice
# for its own language. Spaces, digits and punctuation stay with the run they're in.
_RUN_SCRIPTS = [
    (re.compile("[\u3040-\u30ff]"), "ja"),
    (re.compile("[\u4e00-\u9fff\u3400-\u4dbf]"), "zh"),
    (re.compile("[\uac00-\ud7af\u1100-\u11ff]"), "ko"),
    (re.compile("[\u0900-\u097f]"), "hi"),
    (re.compile("[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]"), "arab"),
    (re.compile("[\u0590-\u05ff]"), "he"),
    (re.compile("[\u0400-\u04ff]"), "ru"),
    (re.compile("[\u0370-\u03ff]"), "el"),
    (re.compile("[\u0e00-\u0e7f]"), "th"),
    (re.compile("[A-Za-z\u00c0-\u024f]"), "latin"),
]
_SCRIPT_LANG = {"ja": "ja-JP", "zh": "zh-CN", "ko": "ko-KR", "hi": "hi-IN", "he": "he-IL",
                "ru": "ru-RU", "el": "el-GR", "th": "th-TH", "other": "und"}  # und = unknown


def _script_of(ch: str) -> str | None:
    for pattern, script in _RUN_SCRIPTS:
        if pattern.match(ch):
            return script
    if ch.isalpha():
        return "other"  # a writing system we don't know: no voice will be guessed for it
    return None  # space, digit, punctuation, emoji...


def segments(text: str, latin_lang: str = "en-US") -> list[tuple[str, str]]:
    """Split text into (language, text) runs, e.g.
    "Thank you 谢谢" -> [("en-US", "Thank you "), ("zh-CN", "谢谢")]."""
    runs: list[list] = []  # [script, text]
    pending = ""  # neutral characters before the first letter
    for ch in text:
        script = _script_of(ch)
        if script is None:
            if runs:
                runs[-1][1] += ch
            else:
                pending += ch
        elif runs and runs[-1][0] == script:
            runs[-1][1] += ch
        else:
            runs.append([script, (pending if not runs else "") + ch])
            pending = ""
    if not runs:
        return [(latin_lang, text)] if text.strip() else []
    arabic_lang = _arabic_script_lang(text)
    out = []
    for script, chunk in runs:
        lang = latin_lang if script == "latin" else arabic_lang if script == "arab" else _SCRIPT_LANG[script]
        if out and out[-1][0] == lang:
            out[-1] = (lang, out[-1][1] + chunk)
        else:
            out.append((lang, chunk))
    return out


@lru_cache(maxsize=1)
def _english():
    with warnings.catch_warnings():  # the library has old-style regex strings
        warnings.simplefilter("ignore", SyntaxWarning)
        import eng_to_ipa
    return eng_to_ipa


def _english_ipa(text: str) -> str:
    if _ACCENTED.search(text):
        return ""  # é, à, ñ...: almost certainly French, Spanish etc. - don't guess
    if _MATH.search(text):
        return ""  # a formula: letters there are symbols, not words
    words = _ENGLISH_WORD.findall(text)
    if not words:
        return ""  # e.g. a math formula
    ipa = _english().convert(" ".join(words)).split()
    unknown = sum(1 for w in ipa if w.endswith("*"))
    if unknown * 3 > len(ipa):
        return ""  # many unknown words: probably not English, so show nothing
    return "/" + " ".join(w.rstrip("*") for w in ipa) + "/"


def _pinyin(text: str) -> str:
    from pypinyin import Style, pinyin

    chinese = re.findall(r"[一-鿿㐀-䶿]+", text)
    return " ".join(s[0] for part in chinese for s in pinyin(part, style=Style.TONE))


_ONE_WORD = re.compile(r"^[^\W\d_]+(?:[-'’][^\W\d_]+)*$")  # letters, optionally joined by - or '
_HAN_ONLY = re.compile(r"^[\u4e00-\u9fff\u3400-\u4dbf]{1,4}$")


def is_single_word(text: str, lang: str) -> bool:
    """Pronunciation lines are shown for single words only - not phrases or sentences.
    Chinese has no spaces, so up to 4 characters with no punctuation counts as a word."""
    text = text.strip()
    if lang == "zh-CN":
        return bool(_HAN_ONLY.match(text))
    return bool(_ONE_WORD.match(text))


def local_phonetic(text: str, lang: str) -> str:
    """An IPA line for English, pinyin for Chinese, otherwise ""."""
    try:
        if lang == "en-US":
            return _english_ipa(text)
        if lang == "zh-CN":
            return _pinyin(text)
    except Exception:  # pronunciation is a nice-to-have; never fail saving an entry
        return ""
    return ""
