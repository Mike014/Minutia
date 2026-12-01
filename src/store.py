"""Encrypted local storage (SQLCipher, AES-256) for meetings, segments and notes."""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from pathlib import Path

import sqlcipher3 as sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    started_at TEXT NOT NULL,
    duration_s REAL DEFAULT 0,
    user_notes TEXT DEFAULT '',
    notes_md TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    speaker TEXT NOT NULL,
    text TEXT NOT NULL,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_segments_meeting ON segments(meeting_id, start_s);
"""

PLAINTEXT_HEADER = b"SQLite format 3\x00"


class DatabaseLocked(RuntimeError):
    """The database cannot be opened with the key (wrong key or corrupted file)."""


def _check_key(key: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("database key must be 64 lowercase hex characters")
    return key


def _apply_key(conn, key: str) -> None:
    # Raw 256-bit key: no passphrase derivation needed, the key is already random.
    conn.execute(f"PRAGMA key = \"x'{_check_key(key)}'\"")


def is_plaintext(path: Path) -> bool:
    if not path.exists() or path.stat().st_size == 0:
        return False
    with open(path, "rb") as f:
        return f.read(16) == PLAINTEXT_HEADER


def _quote_identifier(name: str) -> str:
    """SQL identifier quoting: wrap in double quotes, double any embedded quote."""
    if "\x00" in name:
        raise ValueError("NUL in SQL identifier")
    return '"' + name.replace('"', '""') + '"'


def _row_counts(conn) -> dict[str, int]:
    # Table names come from the database file being migrated, i.e. untrusted input:
    # identifiers cannot be bound as parameters, so they are quoted explicitly.
    tables = [r[0] for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type='table'")]
    return {
        t: conn.execute(f"SELECT count(*) FROM main.{_quote_identifier(t)}").fetchone()[0]  # nosec B608 - quoted identifier
        for t in tables
    }


def encrypt_existing(path: Path, key: str) -> None:
    """Migrate a plaintext SQLite file to SQLCipher in place, without a window for data loss.

    1. export to <db>.enc   2. reopen it with the key and compare row counts
    3. keep the plaintext as <db>.plain, atomically move the encrypted file into place
    4. only then wipe and delete the plaintext copy
    A failure at any step leaves the original plaintext database untouched.
    """
    key = _check_key(key)
    tmp = path.with_suffix(path.suffix + ".enc")
    backup = path.with_suffix(path.suffix + ".plain")
    for leftover in (tmp, backup):
        if leftover.exists():
            leftover.unlink()

    conn = sqlite3.connect(str(path))
    try:
        expected = _row_counts(conn)
        conn.execute(f"ATTACH DATABASE ? AS enc KEY \"x'{key}'\"", (str(tmp),))
        conn.execute("SELECT sqlcipher_export('enc')")
        conn.execute("DETACH DATABASE enc")
    finally:
        conn.close()

    check = sqlite3.connect(str(tmp))
    try:
        _apply_key(check, key)
        if _row_counts(check) != expected:
            raise RuntimeError("Encrypted copy does not match the original: migration aborted")
    except Exception:
        check.close()
        tmp.unlink(missing_ok=True)
        raise
    check.close()

    os.replace(path, backup)
    try:
        os.replace(tmp, path)
    except Exception:
        os.replace(backup, path)  # put the original back
        raise
    _overwrite_and_remove(backup)


def _overwrite_and_remove(path: Path) -> None:
    """Best-effort wipe of the old plaintext file before deleting it."""
    size = path.stat().st_size
    with open(path, "r+b") as f:
        f.write(b"\x00" * size)
        f.flush()
        os.fsync(f.fileno())
    path.unlink()


class Store:
    def __init__(self, path: Path, key: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        backup = path.with_suffix(path.suffix + ".plain")
        if not path.exists() and backup.exists():
            os.replace(backup, path)  # a previous migration was interrupted: recover the original
        if is_plaintext(path):
            encrypt_existing(path, key)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        _apply_key(self._db, key)
        try:
            self._db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.DatabaseError as exc:
            self._db.close()
            raise DatabaseLocked(
                "Impossibile aprire il database: chiave errata o file danneggiato. "
                "La chiave è in Gestione credenziali di Windows (voce 'Minutia')."
            ) from exc
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA secure_delete = ON")  # deleted rows are overwritten
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def close(self) -> None:
        self._db.close()

    def _run(self, sql: str, args: tuple = ()):
        with self._lock, self._db:
            return self._db.execute(sql, args)

    def new_meeting(self) -> int:
        now = datetime.now()
        return self._run(
            "INSERT INTO meetings(title, started_at) VALUES (?, ?)",
            (f"Riunione {now:%d/%m %H:%M}", now.isoformat(timespec="seconds")),
        ).lastrowid

    def add_segment(self, meeting_id: int, speaker: str, text: str, start_s: float, end_s: float) -> None:
        self._run(
            "INSERT INTO segments(meeting_id, speaker, text, start_s, end_s) VALUES (?,?,?,?,?)",
            (meeting_id, speaker, text, start_s, end_s),
        )

    def update(self, meeting_id: int, **fields) -> None:
        allowed = {"title", "duration_s", "user_notes", "notes_md"}
        cols = [k for k in fields if k in allowed]
        if cols:
            self._run(
                # nosec B608 - column names come only from the fixed allow-list above
                f"UPDATE meetings SET {', '.join(f'{c}=?' for c in cols)} WHERE id=?",  # nosec B608
                (*[fields[c] for c in cols], meeting_id),
            )

    def delete(self, meeting_id: int) -> None:
        self._run("DELETE FROM meetings WHERE id=?", (meeting_id,))

    def meetings(self):
        return self._run("SELECT * FROM meetings ORDER BY started_at DESC").fetchall()

    def meeting(self, meeting_id: int):
        return self._run("SELECT * FROM meetings WHERE id=?", (meeting_id,)).fetchone()

    def segments(self, meeting_id: int):
        return self._run("SELECT * FROM segments WHERE meeting_id=? ORDER BY start_s, id", (meeting_id,)).fetchall()

    def transcript(self, meeting_id: int) -> str:
        return "\n".join(f"[{fmt_time(s['start_s'])}] {s['speaker']}: {s['text']}" for s in self.segments(meeting_id))


def fmt_time(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60:02d}:{seconds % 60:02d}" if seconds < 3600 else f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
