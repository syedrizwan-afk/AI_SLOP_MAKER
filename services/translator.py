import json
import re
import urllib.parse
import urllib.request
from typing import Dict, List

SUPPORTED_LANGUAGES = ("English", "Hindi", "Arabic", "Hinglish")

_LANG_CODE_MAP = {
    "english": "en",
    "hindi": "hi",
    "arabic": "ar",
    "hinglish": "hi",
}


def normalize_language(lang: str, default: str = "Hindi") -> str:
    low = (lang or "").strip().lower()
    if low in ("en", "english"):
        return "English"
    if low in ("hi", "hindi"):
        return "Hindi"
    if low in ("ar", "arabic"):
        return "Arabic"
    if low in ("hinglish", "hi-en"):
        return "Hinglish"
    return default


def language_slug(lang: str) -> str:
    return normalize_language(lang).lower()


def _google_translate_raw(text: str, target_code: str, include_roman: bool = False) -> dict:
    q = urllib.parse.quote(text)
    dt_parts = "dt=t&dt=rm" if include_roman else "dt=t"
    url = (
        f"https://translate.googleapis.com/translate_a/single"
        f"?client=gtx&sl=auto&tl={target_code}&{dt_parts}&q={q}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    translated_chunks = []
    roman_chunks = []
    if isinstance(data, list) and data and isinstance(data[0], list):
        for seg in data[0]:
            if not isinstance(seg, list):
                continue
            if len(seg) > 0 and seg[0]:
                translated_chunks.append(str(seg[0]))
            if include_roman and len(seg) > 3 and seg[3]:
                roman_chunks.append(str(seg[3]))
            elif include_roman and len(seg) > 2 and seg[2]:
                roman_chunks.append(str(seg[2]))

    return {
        "translated": " ".join(translated_chunks).strip() or text,
        "roman": " ".join(roman_chunks).strip(),
    }


def translate_text(text: str, target_language: str) -> str:
    """Translate or adapt text into English, Hindi, Arabic, or Hinglish."""
    clean = (text or "").strip()
    if not clean:
        return ""

    norm = normalize_language(target_language)
    code = _LANG_CODE_MAP.get(norm.lower(), "hi")

    try:
        if norm == "Hinglish":
            res = _google_translate_raw(clean, "hi", include_roman=True)
            roman = res.get("roman") or res.get("translated") or clean
            # Keep natural sentence spacing
            return re.sub(r"\s+", " ", roman).strip()
        res = _google_translate_raw(clean, code, include_roman=False)
        return re.sub(r"\s+", " ", res.get("translated") or clean).strip()
    except Exception:
        return clean


def translate_storyboard_texts(
    storyboard: List[Dict],
    target_language: str,
    source_language: str = "Hindi",
) -> List[Dict]:
    """Return a copy of storyboard scenes with narration & on_screen_text in target_language."""
    norm_target = normalize_language(target_language)
    norm_source = normalize_language(source_language)
    if norm_target == norm_source:
        return [dict(s) for s in storyboard if isinstance(s, dict)]

    out = []
    for s in storyboard:
        if not isinstance(s, dict):
            continue
        sc = dict(s)
        narr = (sc.get("narration") or "").strip()
        title = (sc.get("on_screen_text") or "").strip()
        if narr:
            sc["narration"] = translate_text(narr, norm_target)
        if title:
            sc["on_screen_text"] = translate_text(title, norm_target)
        out.append(sc)
    return out
