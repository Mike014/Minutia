"""Mask personal data before a transcript leaves the PC.

Regex masking always runs.
If presidio-analyzer + spaCy it_core_news_md are installed, names and places are
masked too. The token -> original map never leaves this process; it is used to put
the real values back into the notes the LLM returns.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .spoken import normalize_spoken

# Order matters: more specific patterns first.
REGEX_PATTERNS: dict[str, str] = {
    "CF": r"\b[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]\b",
    "IBAN": r"\bIT\d{2}(?:\s?[A-Z0-9]){23}\b",
    "EMAIL": r"\b[\w.\-]+@[\w.\-]+\.\w+\b",
    # +39 / 0039 prefix optional; spaces, dashes, dots, commas or slashes between digit groups.
    "TEL": r"(?<![\w+])(?:(?:\+|00)39[\s\-]?)?(?:3\d{2}|0\d{1,3})(?:[\s\-.,/]{0,2}\d){5,8}\b",
    "INDIRIZZO": (
        r"\b(?:via|viale|piazza|corso|largo|vicolo)\s+[A-Za-zÀ-ÿ][\w'.\-]*"
        r"(?:\s+[A-Za-zÀ-ÿ][\w'.\-]*){0,3}\s*,?\s*\d{1,4}[A-Za-z]?\b"
    ),
    # Any other long digit run (dictated codes, IBAN fragments, card numbers...).
    "NUM": r"\b\d{6,}\b",
}


@dataclass
class Masked:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)
    ner_used: bool = False


class PiiMasker:
    def __init__(self) -> None:
        self._analyzer = None
        self._ner_error: str | None = None
        self._counter = 0

    @property
    def ner_status(self) -> str:
        if self._analyzer is not None:
            return "Presidio attivo (nomi e luoghi mascherati)"
        return f"solo regex ({self._ner_error})" if self._ner_error else "solo regex"

    def _token(self, kind: str, raw: str, mapping: dict[str, str], reverse: dict[str, str]) -> str:
        if raw in reverse:
            return reverse[raw]
        self._counter += 1
        token = f"[{kind}_{self._counter}]"
        mapping[token], reverse[raw] = raw, token
        return token

    def _try_presidio(self) -> None:
        if self._analyzer is not None or self._ner_error is not None:
            return
        try:
            from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
            from presidio_analyzer.nlp_engine import NlpEngineProvider

            nlp = NlpEngineProvider(
                nlp_configuration={"nlp_engine_name": "spacy", "models": [{"lang_code": "it", "model_name": "it_core_news_md"}]}
            ).create_engine()
            registry = RecognizerRegistry(supported_languages=["it"])
            registry.load_predefined_recognizers(nlp_engine=nlp, languages=["it"])
            self._analyzer = AnalyzerEngine(nlp_engine=nlp, registry=registry, supported_languages=["it"])
        except Exception as exc:  # noqa: BLE001
            self._ner_error = type(exc).__name__ if not isinstance(exc, ImportError) else "Presidio non installato"

    def mask(self, text: str) -> Masked:
        mapping: dict[str, str] = {}
        reverse: dict[str, str] = {}
        # Speech-to-text writes numbers and emails in words: normalize first,
        # otherwise none of the patterns below can match a real transcript.
        out = normalize_spoken(text)
        for kind, pattern in REGEX_PATTERNS.items():
            out = re.sub(pattern, lambda m, k=kind: self._token(k, m.group(0), mapping, reverse), out, flags=re.IGNORECASE)

        self._try_presidio()
        if self._analyzer is None:
            return Masked(out, mapping, False)

        results = self._analyzer.analyze(text=out, language="it", entities=["PERSON", "LOCATION"])
        kinds = {"PERSON": "PERSONA", "LOCATION": "LUOGO"}
        for r in sorted(results, key=lambda r: r.start, reverse=True):
            raw = out[r.start : r.end]
            if raw.startswith("[") or raw.casefold() in {"buongiorno", "buonasera"}:
                continue
            out = out[: r.start] + self._token(kinds[r.entity_type], raw, mapping, reverse) + out[r.end :]
        return Masked(out, mapping, True)


def unmask(text: str, mapping: dict[str, str]) -> str:
    for token, raw in mapping.items():
        text = text.replace(token, raw)
    return text
