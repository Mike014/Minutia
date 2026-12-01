"""Meeting notes from a transcript via OpenRouter."""

from __future__ import annotations

import json
import os
import re
import ssl
from typing import Any
from urllib.parse import urlsplit

import certifi
import httpx

from . import secrets_store
from .pii import PiiMasker, unmask

SYSTEM = """Sei un assistente che scrive note di riunione in italiano.
Ricevi la trascrizione automatica (può contenere errori di riconoscimento vocale).
"Io" è l'utente, "Altri" sono gli altri partecipanti.
I token tra parentesi quadre come [PERSONA_3] o [EMAIL_1] sono dati mascherati: riportali identici, non inventarli.
Restituisci SOLO JSON valido con queste chiavi:
- titolo (string, max 8 parole)
- riassunto (string, 2-4 frasi)
- punti_chiave (array di string)
- decisioni (array di string)
- azioni (array di oggetti {chi, cosa, entro}; entro può essere stringa vuota)
- domande_aperte (array di string)
Sii conciso e fedele alla trascrizione: non aggiungere fatti non detti. Array vuoti se non c'è nulla."""


ALLOWED_HOSTS = frozenset({"openrouter.ai", "eu.openrouter.ai"})

_FRIENDLY_ERRORS = {
    401: "OpenRouter ha rifiutato la chiave (401): è errata o è stata revocata. "
    "Inseriscine una valida da ⚙ Impostazioni (openrouter.ai → Keys).",
    402: "Credito OpenRouter esaurito (402): ricarica il credito su openrouter.ai.",
    429: "Troppe richieste a OpenRouter (429): riprova tra poco.",
}


def tls_context() -> ssl.SSLContext:
    """TLS 1.2+, certificate and hostname verification, CAs only from the pinned certifi bundle."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def check_endpoint(url: str) -> None:
    """The API key and the transcript go only to OpenRouter, over HTTPS.

    OPENROUTER_BASE_URL comes from the environment or .env, both writable by
    anything running as the user: without this check, changing one variable would
    send the key and every meeting to another server.
    """
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError("OPENROUTER_BASE_URL must use https://")
    if parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError("OPENROUTER_BASE_URL must not contain credentials or a custom port")
    if (parts.hostname or "").lower() not in ALLOWED_HOSTS:
        raise ValueError(f"OPENROUTER_BASE_URL host not allowed: {parts.hostname!r} (allowed: {sorted(ALLOWED_HOSTS)})")


class OpenRouter:
    def __init__(self) -> None:
        self.model = os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini")
        self.base_url = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
        check_endpoint(self.base_url)

    @property
    def api_key(self) -> str:
        # Read from Windows Credential Manager on each use, never cached on disk.
        return secrets_store.get_api_key()

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def chat_json(self, system: str, user: str) -> dict[str, Any]:
        if not self.enabled:
            raise RuntimeError("Chiave OpenRouter non impostata (Impostazioni)")
        resp = httpx.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}", "X-Title": "Minutia"},
            json={
                "model": self.model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
            timeout=90.0,
            # Ignore SSL_CERT_FILE / SSL_CERT_DIR / HTTPS_PROXY / ALL_PROXY / NETRC:
            # anyone able to set them could proxy and re-sign this connection and
            # read the API key and the transcript. Trust only the pinned certifi CAs.
            trust_env=False,
            verify=tls_context(),
            follow_redirects=False,
        )
        if resp.status_code in _FRIENDLY_ERRORS:
            raise RuntimeError(_FRIENDLY_ERRORS[resp.status_code])
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", content, flags=re.DOTALL)
            if not match:
                raise
            return json.loads(match.group(0))


def _strings(value: Any) -> list[str]:
    return [str(v).strip() for v in value if str(v).strip()] if isinstance(value, list) else []


def to_markdown(notes: dict[str, Any]) -> str:
    lines = [f"# {notes.get('titolo') or 'Riunione'}", "", str(notes.get("riassunto") or "").strip(), ""]
    for key, title in (("punti_chiave", "Punti chiave"), ("decisioni", "Decisioni"), ("domande_aperte", "Domande aperte")):
        items = _strings(notes.get(key))
        if items:
            lines += [f"## {title}", *[f"- {i}" for i in items], ""]
    actions = [a for a in notes.get("azioni") or [] if isinstance(a, dict) and a.get("cosa")]
    if actions:
        lines.append("## Azioni")
        for a in actions:
            who = f"**{a.get('chi')}**: " if a.get("chi") else ""
            due = f" _(entro {a.get('entro')})_" if a.get("entro") else ""
            lines.append(f"- [ ] {who}{a['cosa']}{due}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


class NotesService:
    def __init__(self) -> None:
        self.llm = OpenRouter()
        self.masker = PiiMasker()

    def generate(self, transcript: str, user_notes: str = "") -> tuple[str, str, str]:
        """Return (title, markdown notes, privacy status). Raises on LLM failure."""
        masked = self.masker.mask(transcript)
        masked_notes = self.masker.mask(user_notes) if user_notes.strip() else None
        user = f"Trascrizione:\n{masked.text}"
        if masked_notes:
            user += f"\n\nAppunti presi a mano dall'utente (priorità alta):\n{masked_notes.text}"
            masked.mapping.update(masked_notes.mapping)
        data = self.llm.chat_json(SYSTEM, user)
        # The LLM output is untrusted: sanitize before it is stored, shown or exported.
        markdown = sanitize_markdown(unmask(to_markdown(data), masked.mapping))
        title = _HTML_TAG.sub("", unmask(str(data.get("titolo") or "Riunione"), masked.mapping)).strip()[:120]
        return title or "Riunione", markdown, self.masker.ner_status


_DEST = r"(?:[^()\s]|\([^()\s]*\))*"  # link destination, one level of nested parentheses
_MD_INLINE_IMAGE = re.compile(rf"!\[([^\]]*)\]\(\s*<?{_DEST}>?(?:\s+[\"'(][^\n]*?[\"')])?\s*\)")
_MD_REF_IMAGE = re.compile(r"!\[([^\]]*)\]\[[^\]]*\]")
_MD_REF_DEFINITION = re.compile(r"(?m)^ {0,3}\[[^\]]+\]:[ \t]*\S.*(?:\n[ \t]+[\"'(].*)?$")
_MD_INLINE_LINK = re.compile(rf"\[([^\]]*)\]\(\s*<?({_DEST})>?(?:\s+[\"'(][^\n]*?[\"')])?\s*\)")
_MD_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_HTML_TAG = re.compile(r"<[^>]+>")


def _image_placeholder(m: re.Match) -> str:
    return f"[immagine rimossa: {m.group(1)}]" if m.group(1) else "[immagine rimossa]"


def _keep_web_links(m: re.Match) -> str:
    text, dest = m.group(1), m.group(2)
    return m.group(0) if re.match(r"(?i)https?://", dest) else text


def sanitize_markdown(md: str) -> str:
    """Reduce untrusted Markdown to text, formatting and http(s) links.

    An image such as ![](file://host/share/x.png), or its reference form
    ![x][r] + [r]: file://host/x.png, makes Markdown viewers open a UNC path, which
    on Windows leaks the user's NTLM hash to that host. Allow-list, not block-list:
    every image and reference definition goes, links survive only if http(s).
    """
    md = _MD_INLINE_IMAGE.sub(_image_placeholder, md)
    md = _MD_REF_IMAGE.sub(_image_placeholder, md)
    md = _MD_REF_DEFINITION.sub("", md)
    md = _MD_INLINE_LINK.sub(_keep_web_links, md)
    md = _MD_REF_LINK.sub(lambda m: m.group(1), md)
    return _HTML_TAG.sub("", md)
