"""Paths that come from the environment or .env must be local.

Opening \\\\host\\share\\x (or a mapped network drive) makes Windows start an SMB
connection that sends the user's NTLM hash to that host. MINUTIA_DB and
VOSK_MODEL_PATH are checked as plain strings *before* anything touches the
filesystem.
"""

from __future__ import annotations

import ntpath
import sys
from pathlib import Path

DRIVE_REMOTE = 4


class UnsafePath(ValueError):
    pass


def _drive_is_remote(drive: str) -> bool:
    if sys.platform != "win32" or not drive:
        return False
    import ctypes

    return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == DRIVE_REMOTE


def require_local_path(value: str | Path, setting: str) -> Path:
    text = str(value).strip()
    if not text:
        raise UnsafePath(f"{setting} è vuoto")
    lowered = text.lower()
    if lowered.startswith("file:"):
        raise UnsafePath(f"{setting} non può essere un URI file: ({text})")
    if text.startswith(("\\\\", "//", "\\/", "/\\")):
        # UNC (\\host\share), device paths (\\?\, \\.\) and their slash variants.
        raise UnsafePath(f"{setting} deve essere un percorso locale, non di rete: {text}")
    drive, _ = ntpath.splitdrive(text)
    if _drive_is_remote(drive):
        raise UnsafePath(f"{setting} è su un'unità di rete ({drive}): usa un disco locale")
    return Path(text)
