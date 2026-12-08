"""Text normalisation for speech synthesis (domain-agnostic).

Neural TTS models often read digits and lone capital letters in the wrong language
("60268" as an English or Chinese number inside an Italian sentence). The narration text
kept for subtitles and fact-checking is unchanged; only what is *spoken* is spelled out.
"""
from __future__ import annotations

import re

_IT_UNITS = ["zero", "uno", "due", "tre", "quattro", "cinque", "sei", "sette", "otto", "nove", "dieci",
             "undici", "dodici", "tredici", "quattordici", "quindici", "sedici", "diciassette", "diciotto",
             "diciannove"]
_IT_TENS = ["", "", "venti", "trenta", "quaranta", "cinquanta", "sessanta", "settanta", "ottanta", "novanta"]
_IT_LETTERS = {"A": "a", "B": "bi", "C": "ci", "D": "di", "E": "e", "F": "effe", "G": "gi", "H": "acca",
               "I": "i", "J": "i lunga", "K": "cappa", "L": "elle", "M": "emme", "N": "enne", "O": "o",
               "P": "pi", "Q": "cu", "R": "erre", "S": "esse", "T": "ti", "U": "u", "V": "vu",
               "W": "doppia vu", "X": "ics", "Y": "ipsilon", "Z": "zeta"}


def _it_below_1000(n: int) -> str:
    if n < 20:
        return _IT_UNITS[n]
    if n < 100:
        t, u = divmod(n, 10)
        word = _IT_TENS[t]
        if u in (1, 8):
            word = word[:-1]  # ventuno, trentotto
        return word + (("tré" if u == 3 else _IT_UNITS[u]) if u else "")
    h, r = divmod(n, 100)
    head = "cento" if h == 1 else _IT_UNITS[h] + "cento"
    if r and (r // 10 == 8 or r == 8):
        head = head[:-1]  # centottanta
    return head + (_it_below_1000(r) if r else "")


def italian_number(n: int) -> str:
    """Cardinal number in Italian words (0 .. 999,999,999,999)."""
    if n < 0:
        return "meno " + italian_number(-n)
    if n < 1000:
        return _it_below_1000(n)
    parts = []
    for value, one, many in ((10 ** 9, "un miliardo", "miliardi"), (10 ** 6, "un milione", "milioni")):
        q, n = divmod(n, value)
        if q:
            parts.append(one if q == 1 else f"{italian_number(q)} {many}")
    q, n = divmod(n, 1000)
    if q:
        parts.append("mille" if q == 1 else _it_below_1000(q) + "mila")
    if n:
        parts.append(_it_below_1000(n))
    # a space between groups keeps very long numbers readable for the TTS model
    return " ".join(parts)


def normalize_for_speech(text: str, language: str) -> str:
    if language != "it":
        return text

    def num(m: re.Match) -> str:
        raw = m.group(0)
        if raw.startswith("-"):
            return "meno " + num(re.match(r".*", raw[1:]))
        if "," in raw:  # Italian decimal comma: 9,5 -> nove virgola cinque
            whole, frac = raw.split(",", 1)
            return f"{italian_number(int(whole.replace('.', '')))} virgola " + " ".join(
                _IT_UNITS[int(d)] for d in frac)
        return italian_number(int(raw.replace(".", "")))

    for abbr, word in (("km/s", "chilometri al secondo"), ("km", "chilometri"), ("°C", "gradi")):
        text = re.sub(rf"(?<=\d)\s*{re.escape(abbr)}\b" if abbr != "°C" else r"(?<=\d)\s*°C",
                      " " + word, text)
    text = re.sub(r"(?:(?<=\s)-|^-)?(?:\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?)", num, text)
    return re.sub(r"(?<![\w'’])([A-Z])(?![\w'’])", lambda m: _IT_LETTERS[m.group(1)], text)
