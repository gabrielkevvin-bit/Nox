"""Adaptive style profile: store numeric signals only, never raw chat text."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

MIN_SAMPLES = 3
EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
WORD_RE = re.compile(r"[a-zA-Z']+")
LAUGH_RE = re.compile(r"(?:wk){2,}|(?:ha){2,}|(?:he){2,}|\blol\b|\blmao\b|awok")
SLANG = {
    "gw", "gue", "gua", "lu", "lo", "loe", "elu", "dong", "sih", "deh", "nih", "tuh",
    "anjir", "anjay", "bjir", "bgt", "yg", "dgn", "udh", "gak", "ga", "gk", "nggak",
    "bro", "sis", "btw", "mager", "gabut", "kuy", "yuk", "santuy", "banget",
}
FORMAL = {
    "anda", "mohon", "silakan", "silahkan", "terima", "kasih", "bapak", "ibu", "saya",
    "hormat", "berkenan", "apakah", "bagaimana", "sehubungan", "please", "kindly",
    "thank", "regards",
}


@dataclass(frozen=True, slots=True)
class Profile:
    formality: float = 0.4
    verbosity: float = 0.4
    humor: float = 0.5
    emoji: float = 0.3
    samples: int = 0


def analyze(text: str) -> dict[str, float | None]:
    lowered = text.lower()
    words = WORD_RE.findall(lowered)
    slang = sum(word in SLANG for word in words)
    formal = sum(word in FORMAL for word in words)
    laugh = bool(LAUGH_RE.search(lowered)) or "😂" in text or "🤣" in text
    return {
        "formality": formal / (slang + formal) if slang + formal else None,
        "verbosity": min(len(text) / 300, 1.0),
        "humor": 1.0 if laugh else (0.3 if len(words) >= 8 else None),
        "emoji": 1.0 if EMOJI_RE.search(text) else 0.0,
    }


def update(profile: Profile, signals: dict[str, float | None]) -> Profile:
    alpha = 0.25 if profile.samples < 5 else 0.1
    values = {}
    for trait in ("formality", "verbosity", "humor", "emoji"):
        signal = signals.get(trait)
        old = getattr(profile, trait)
        value = old if signal is None else old + alpha * (signal - old)
        values[trait] = min(1.0, max(0.0, value))
    return replace(profile, samples=profile.samples + 1, **values)


def describe(profile: Profile) -> str:
    if profile.samples < MIN_SAMPLES:
        return "Gaya: santai tapi rapi, jawab ringkas."
    parts = []
    if profile.formality < 0.35:
        parts.append("Bahasa: santai/gaul, boleh pakai 'gue/lu' kalau user juga begitu.")
    elif profile.formality > 0.65:
        parts.append("Bahasa: sopan dan rapi, hindari slang.")
    else:
        parts.append("Bahasa: santai tapi rapi.")
    if profile.verbosity < 0.3:
        parts.append("Panjang jawaban: sangat singkat (1-3 kalimat).")
    elif profile.verbosity > 0.7:
        parts.append("Panjang jawaban: lebih detail dan terstruktur.")
    else:
        parts.append("Panjang jawaban: ringkas (3-6 kalimat).")
    if profile.humor > 0.6:
        parts.append("Boleh bercanda ringan.")
    elif profile.humor < 0.25:
        parts.append("Minim candaan.")
    if profile.emoji > 0.6:
        parts.append("Boleh pakai emoji sesekali.")
    elif profile.emoji < 0.2:
        parts.append("Jangan pakai emoji.")
    return " ".join(parts)
