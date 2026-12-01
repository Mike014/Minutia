"""Secrets in Windows Credential Manager (DPAPI-protected, bound to the Windows user).

Two secrets live here and never on disk in plain text:
- the random 256-bit key that encrypts the SQLite database
- the OpenRouter API key
"""

from __future__ import annotations

import re
import secrets
from pathlib import Path

import keyring

SERVICE = "Minutia"
DB_KEY = "database-key"
API_KEY = "openrouter-api-key"


SECURE_BACKENDS = frozenset({"keyring.backends.Windows.WinVaultKeyring"})


class InsecureKeyring(RuntimeError):
    pass


def require_secure_backend() -> None:
    """Refuse to run if keyring would store secrets somewhere other than Credential Manager.

    keyring picks the highest-priority backend installed; a package such as
    keyrings.alt adds backends that write secrets to plain files.
    """
    backend = keyring.get_keyring()
    name = f"{type(backend).__module__}.{type(backend).__qualname__}"
    if name not in SECURE_BACKENDS:
        raise InsecureKeyring(
            f"Keyring backend {name!r} is not Windows Credential Manager: refusing to store secrets with it."
        )


def get_or_create_db_key() -> str:
    """64 hex chars (256 bits). Created once, on first run."""
    key = keyring.get_password(SERVICE, DB_KEY)
    if not key:
        key = secrets.token_hex(32)
        keyring.set_password(SERVICE, DB_KEY, key)
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise RuntimeError("Database key in Credential Manager is malformed")
    return key


_OPENROUTER_KEY = re.compile(r"sk-or-(?:v\d+-)?[A-Za-z0-9_-]{20,}")


def looks_like_openrouter_key(value: str) -> bool:
    """OpenRouter keys look like sk-or-v1-<64 hex>. Catches pasting the wrong thing
    (for example a password), which would otherwise be stored and sent to the API."""
    return bool(_OPENROUTER_KEY.fullmatch(value.strip()))


def get_api_key() -> str:
    return keyring.get_password(SERVICE, API_KEY) or ""


def set_api_key(value: str) -> None:
    value = value.strip()
    if value:
        keyring.set_password(SERVICE, API_KEY, value)
    else:
        try:
            keyring.delete_password(SERVICE, API_KEY)
        except keyring.errors.PasswordDeleteError:
            pass


def migrate_api_key_from_env(env_path: Path, env_value: str) -> bool:
    """Move a plaintext OPENROUTER_API_KEY from .env into Credential Manager.

    Returns True when a key was moved. The .env line is blanked so the secret
    no longer sits on disk.
    """
    if not env_value.strip():
        return False
    set_api_key(env_value)
    if env_path.exists():
        text = env_path.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^(\s*OPENROUTER_API_KEY\s*=).*$", r"\1", text)
        env_path.write_text(text, encoding="utf-8")
    return True
