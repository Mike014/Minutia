"""Turn spoken Italian (as Vosk writes it) back into written form, so PII regexes work.

Vosk writes what it hears: "trecentotrentatre uno due tre" instead of "333123",
"mario punto rossi chiocciola gmail punto com" instead of "mario.rossi@gmail.com",
"via roma dodici" instead of "via roma 12". Without this step the PII masker sees
no digits and no "@", and personal data reaches the LLM unmasked.
"""

from __future__ import annotations

import re
import unicodedata

_UNITS = {
    "zero": 0, "uno": 1, "un": 1, "una": 1, "due": 2, "tre": 3, "quattro": 4,
    "cinque": 5, "sei": 6, "sette": 7, "otto": 8, "nove": 9,
}
_TEENS = {
    "dieci": 10, "undici": 11, "dodici": 12, "tredici": 13, "quattordici": 14, "quindici": 15,
    "sedici": 16, "diciassette": 17, "diciotto": 18, "diciannove": 19,
}
_TENS = [
    ("venti", 20), ("trenta", 30), ("quaranta", 40), ("cinquanta", 50),
    ("sessanta", 60), ("settanta", 70), ("ottanta", 80), ("novanta", 90),
]
# Articles that are also numbers: converted only inside a run of numbers.
_AMBIGUOUS = {"un", "una", "uno"}


def _plain(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", word.lower()) if unicodedata.category(c) != "Mn")


def parse_number(word: str) -> int | None:
    """Parse one Italian number word ('trecentotrentatre' -> 333). None if not a number."""
    w = _plain(word)
    if not w or not w.isalpha():
        return None
    if w in _UNITS:
        return _UNITS[w]
    if w in _TEENS:
        return _TEENS[w]
    if w == "cento":
        return 100
    if w == "mille":
        return 1000
    if "mila" in w:
        head, tail = w.split("mila", 1)
        h = parse_number(head)
        t = parse_number(tail) if tail else 0
        return None if h is None or t is None or h < 2 else h * 1000 + t
    if w.startswith("mille"):
        t = parse_number(w[5:])
        return None if t is None else 1000 + t
    if "cent" in w:
        head, tail = w.split("cent", 1)
        h = parse_number(head) if head else 1
        if h is None or h < 1 or h > 9:
            return None
        if tail.startswith("o"):
            rest = tail[1:]
            t = 0 if not rest else parse_number(rest)
            if t is None and rest.startswith("t"):  # "centotto", "centottanta": elided 'o'
                t = parse_number("o" + rest)
        else:
            t = parse_number(tail) if tail else 0  # unusual but harmless
        return None if t is None else h * 100 + t
    for name, value in _TENS:
        if w == name:
            return value
        if w.startswith(name) and w[len(name):] in {"due", "tre", "quattro", "cinque", "sei", "sette", "nove"}:
            return value + _UNITS[w[len(name):]]  # trentatre, quarantadue
        stem = name[:-1]  # elided before a vowel: ventuno, trentotto
        if w in (stem + "uno", stem + "otto"):
            return value + _UNITS[w[len(stem):]]
    return None


_TOKEN = re.compile(r"(\S+)")


def numbers_to_digits(text: str) -> str:
    """Replace runs of spoken numbers with their digits, concatenated.

    Dictated phone numbers, IBANs and codes are read in groups
    ("tre tre tre, uno due tre"), so a run becomes one digit string. Spaces
    inside a run are dropped; any other whitespace (newlines) is preserved and
    ends the run.
    """
    parts = _TOKEN.split(text)  # [ws, tok, ws, tok, ..., ws]
    out: list[str] = []
    run: list[tuple[str, int]] = []

    def flush() -> None:
        if not run:
            return
        if len(run) == 1 and _plain(run[0][0]) in _AMBIGUOUS:
            out.append(run[0][0])  # "un", "una", "uno" alone are articles
        else:
            out.append("".join(str(v) for _, v in run))
        run.clear()

    pending = ""  # space after a number: dropped if the run continues, kept otherwise
    for i, part in enumerate(parts):
        if i % 2 == 0:  # whitespace
            if run and part and "\n" not in part:
                pending = part
                continue
            flush()
            out.append(part)
            continue
        core = part.rstrip(".,;:!?")
        value = parse_number(core)
        if value is None:
            flush()
            out.append(pending)
            pending = ""
            out.append(part)
            continue
        pending = ""
        run.append((core, value))
        if core != part:  # trailing punctuation ends the run
            flush()
            out.append(part[len(core):])
    flush()
    out.append(pending)
    return "".join(out)


_WORD = r"[a-z0-9]+"
_SEP = r" (?:punto|trattino basso|trattino|underscore) "
_SPOKEN_EMAIL = re.compile(
    rf"\b({_WORD}(?:{_SEP}{_WORD})*) (?:chiocciola|at) ({_WORD}(?: punto {_WORD})+)\b",
    flags=re.IGNORECASE,
)


def _join_email(m: re.Match) -> str:
    def glue(s: str) -> str:
        s = re.sub(r" trattino basso | underscore ", "_", s, flags=re.IGNORECASE)
        s = re.sub(r" trattino ", "-", s, flags=re.IGNORECASE)
        return re.sub(r" punto ", ".", s, flags=re.IGNORECASE)

    return f"{glue(m.group(1))}@{glue(m.group(2))}"


def normalize_spoken(text: str) -> str:
    return _SPOKEN_EMAIL.sub(_join_email, numbers_to_digits(text))
