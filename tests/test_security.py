"""Security controls. Each test maps to a weak spot of the security benchmark
(see SECURITY.md) and proves Minutia does not have it."""

import os
import shutil
import sqlite3 as plain_sqlite
import subprocess
import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QUrl
from PyQt5.QtWidgets import QMessageBox

from conftest import ROOT, TEST_KEY, VOSK_MODEL, needs_model
from src import secrets_store
from src.integrity import IntegrityError, verify_model
from src.store import DatabaseLocked, Store, is_plaintext

SECRET = "Contratto riservato con ACME per 1.2 milioni"


# --- 1. Data at rest: SQLCipher -------------------------------------------------------


def _fill(path: Path, key=TEST_KEY) -> int:
    s = Store(path, key)
    mid = s.new_meeting()
    s.add_segment(mid, "Altri", SECRET, 0, 1)
    s.update(mid, notes_md=f"# {SECRET}", user_notes=SECRET)
    s.close()
    return mid


def test_database_file_is_encrypted(tmp_path):
    db = tmp_path / "m.db"
    _fill(db)
    raw = db.read_bytes()
    assert not raw.startswith(b"SQLite format 3")
    assert SECRET.encode() not in raw
    assert b"Contratto" not in raw and b"meetings" not in raw  # not even the schema


def test_database_unreadable_by_plain_sqlite(tmp_path):
    db = tmp_path / "m.db"
    _fill(db)
    conn = plain_sqlite.connect(db)
    with pytest.raises(plain_sqlite.DatabaseError):
        conn.execute("SELECT * FROM meetings").fetchall()
    conn.close()


def test_wrong_key_is_refused(tmp_path):
    db = tmp_path / "m.db"
    _fill(db)
    with pytest.raises(DatabaseLocked):
        Store(db, "cd" * 32)


def test_malformed_key_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        Store(tmp_path / "m.db", "not-hex' ; DROP TABLE x; --")


def test_plaintext_database_is_migrated_and_wiped(tmp_path):
    db = tmp_path / "old.db"
    conn = plain_sqlite.connect(db)
    conn.executescript(
        "CREATE TABLE meetings (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, started_at TEXT NOT NULL,"
        " duration_s REAL DEFAULT 0, user_notes TEXT DEFAULT '', notes_md TEXT DEFAULT '');"
    )
    conn.execute("INSERT INTO meetings(title, started_at) VALUES (?, '2026-01-01T10:00:00')", (SECRET,))
    conn.commit()
    conn.close()
    assert is_plaintext(db)

    s = Store(db, TEST_KEY)
    assert s.meetings()[0]["title"] == SECRET  # data survived
    s.close()
    assert not is_plaintext(db)
    assert SECRET.encode() not in db.read_bytes()
    assert not (tmp_path / "old.db.enc").exists()


def test_secure_delete_enabled(store):
    assert store._db.execute("PRAGMA secure_delete").fetchone()[0] == 1


# --- 2. Secrets: Windows Credential Manager, never on disk -----------------------------


def test_db_key_created_once_and_stable(memory_keyring):
    k1 = secrets_store.get_or_create_db_key()
    k2 = secrets_store.get_or_create_db_key()
    assert k1 == k2 and len(k1) == 64
    assert memory_keyring.data[("Minutia", "database-key")] == k1


def test_db_keys_are_random(memory_keyring):
    k1 = secrets_store.get_or_create_db_key()
    memory_keyring.data.clear()
    assert secrets_store.get_or_create_db_key() != k1


def test_corrupted_db_key_is_detected(memory_keyring):
    memory_keyring.data[("Minutia", "database-key")] = "short"
    with pytest.raises(RuntimeError, match="malformed"):
        secrets_store.get_or_create_db_key()


def test_api_key_set_and_remove(memory_keyring):
    secrets_store.set_api_key("  sk-or-123  ")
    assert secrets_store.get_api_key() == "sk-or-123"
    secrets_store.set_api_key("")
    assert secrets_store.get_api_key() == ""
    secrets_store.set_api_key("")  # removing twice is fine


def test_api_key_is_moved_out_of_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_MODEL=x\nOPENROUTER_API_KEY=sk-or-secret\nOTHER=1\n", encoding="utf-8")
    assert secrets_store.migrate_api_key_from_env(env, "sk-or-secret")
    text = env.read_text(encoding="utf-8")
    assert "sk-or-secret" not in text
    assert "OPENROUTER_API_KEY=\n" in text and "OPENROUTER_MODEL=x" in text and "OTHER=1" in text
    assert secrets_store.get_api_key() == "sk-or-secret"


def test_no_migration_when_env_key_empty(tmp_path):
    assert not secrets_store.migrate_api_key_from_env(tmp_path / ".env", "")


def test_secrets_never_written_to_disk(tmp_path, monkeypatch):
    """Full app start with a key in .env: afterwards no file holds the key or DB key."""
    import main

    monkeypatch.setattr(main, "ROOT", tmp_path)
    monkeypatch.setattr(main, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(secrets_store, "require_secure_backend", lambda: None)  # in-memory test keyring
    monkeypatch.delenv("MINUTIA_DB", raising=False)
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=sk-or-leak-test\n", encoding="utf-8")
    monkeypatch.setattr("src.ui.run", lambda store, model: (store.add_segment(store.new_meeting(), "Io", "x", 0, 1), store.close(), 0)[2])
    assert main.main() == 0
    db_key = secrets_store.get_or_create_db_key()
    for f in tmp_path.rglob("*"):
        if f.is_file():
            raw = f.read_bytes()
            assert b"sk-or-leak-test" not in raw, f
            assert db_key.encode() not in raw, f


def test_api_key_entered_in_settings_goes_to_keyring(qtbot, store, monkeypatch):
    from PyQt5.QtWidgets import QInputDialog

    from src import ui

    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("sk-or-v1-" + "a" * 64, True)))
    w = ui.MainWindow(store, "model")
    qtbot.addWidget(w)
    w._settings()
    assert secrets_store.get_api_key() == "sk-or-v1-" + "a" * 64


# --- 3. Transport ----------------------------------------------------------------------


def test_plain_http_endpoint_is_refused(monkeypatch):
    from src.summarize import OpenRouter

    monkeypatch.setenv("OPENROUTER_BASE_URL", "http://evil.example/api")
    with pytest.raises(ValueError, match="https"):
        OpenRouter()


# --- 4. Integrity of the speech model (ASAR-integrity equivalent) ----------------------


@pytest.fixture
def model_copy(tmp_path):
    dst = tmp_path / "model"
    shutil.copytree(VOSK_MODEL, dst)
    return dst


@needs_model
def test_pristine_model_passes():
    verify_model(Path(VOSK_MODEL))


@needs_model
def test_tampered_model_file_is_refused(model_copy):
    target = model_copy / "conf" / "model.conf"
    target.write_bytes(target.read_bytes() + b"\n--evil\n")
    with pytest.raises(IntegrityError, match="modificati: conf/model.conf"):
        verify_model(model_copy)


@needs_model
def test_extra_file_in_model_is_refused(model_copy):
    (model_copy / "payload.dll").write_bytes(b"MZ")
    with pytest.raises(IntegrityError, match="inattesi: payload.dll"):
        verify_model(model_copy)


@needs_model
def test_missing_model_file_is_refused(model_copy):
    (model_copy / "conf" / "model.conf").unlink()
    with pytest.raises(IntegrityError, match="mancanti"):
        verify_model(model_copy)


@needs_model
def test_asr_refuses_tampered_model(model_copy):
    from src import asr

    (model_copy / "README").write_text("tampered")
    with pytest.raises(IntegrityError):
        asr.load_model(str(model_copy))


# --- 5. Supply chain: hash-locked dependencies -----------------------------------------


@pytest.mark.parametrize("lockfile", ["requirements.txt", "requirements-dev.txt"])
def test_every_dependency_is_pinned_with_hash(lockfile):
    text = (ROOT / lockfile).read_text(encoding="utf-8")
    blocks = [b for b in text.split("\n") if b and not b.startswith((" ", "#", "-"))]
    assert blocks, "lock file is empty"
    for line in blocks:
        assert "==" in line, f"unpinned: {line}"
    import re

    assert len(re.findall(r"(?m)^[A-Za-z0-9_.\-]+==", text)) == len(
        re.findall(r"(?m)^[A-Za-z0-9_.\-]+==[^\n]*\\\n\s+--hash=sha256:", text)
    ), "a pinned package has no hash"


def test_setup_script_verifies_model_hash():
    script = (ROOT / "scripts" / "setup.ps1").read_text(encoding="utf-8")
    assert "9ec65e75861d1c6c2e457cccd932705340dcdf233f5b239f00733b4de0bf3267" in script
    assert "--require-hashes" in script


# --- 6. Environment-variable code injection (NODE_OPTIONS equivalent) ------------------


def test_isolated_mode_ignores_pythonpath_injection(tmp_path):
    evil = tmp_path / "evil"
    evil.mkdir()
    marker = tmp_path / "pwned.txt"
    (evil / "sitecustomize.py").write_text(f"open(r'{marker}', 'w').write('x')\n")
    startup = tmp_path / "startup.py"
    startup.write_text(f"open(r'{marker}', 'w').write('x')\n")
    env = {**os.environ, "PYTHONPATH": str(evil), "PYTHONSTARTUP": str(startup)}

    subprocess.run([sys.executable, "-c", "pass"], env=env, check=True)
    assert marker.exists(), "sanity: injection works without -I"
    marker.unlink()

    subprocess.run([sys.executable, "-I", "-c", "pass"], env=env, check=True)
    assert not marker.exists(), "isolated mode must ignore PYTHONPATH"


def test_main_relaunches_itself_isolated(monkeypatch):
    import main

    calls = []
    monkeypatch.setattr(main.subprocess, "call", lambda args: calls.append(args) or 0)
    monkeypatch.setattr(main, "FROZEN", False)
    monkeypatch.setattr(main.sys, "flags", type("F", (), {"isolated": 0})())
    with pytest.raises(SystemExit):
        main.ensure_isolated()
    assert calls[0][1] == "-I"


def test_main_does_not_relaunch_when_already_isolated(monkeypatch):
    import main

    monkeypatch.setattr(main.sys, "flags", type("F", (), {"isolated": 1})())
    monkeypatch.setattr(main.subprocess, "call", lambda args: pytest.fail("should not relaunch"))
    main.ensure_isolated()


# --- 7. Untrusted LLM output (file:// privileges equivalent) ---------------------------


@pytest.fixture
def window(qtbot, store, monkeypatch):
    from src import ui

    opened = []
    monkeypatch.setattr(ui.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url.toString())))
    w = ui.MainWindow(store, "model")
    qtbot.addWidget(w)
    w.opened = opened
    return w


def test_links_are_not_followed_automatically(window):
    assert not window.ai_view.openLinks()
    assert not window.ai_view.openExternalLinks()


@pytest.mark.parametrize("url", ["file:///C:/Windows/System32/calc.exe", "javascript:alert(1)", "ms-settings:privacy"])
def test_dangerous_schemes_are_blocked(window, monkeypatch, url):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: pytest.fail("must not even ask")))
    window._confirm_link(QUrl(url))
    assert window.opened == []


def test_https_link_needs_confirmation(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    window._confirm_link(QUrl("https://evil.example/login"))
    assert window.opened == []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    window._confirm_link(QUrl("https://docs.example.org"))
    assert window.opened == ["https://docs.example.org"]


def test_transcript_html_is_escaped(window):
    window._append_segment("Altri", '<a href="file:///C:/x">clicca</a><img src=x>', 0)
    html = window.transcript_view.toHtml()
    assert "file:///C:/x" not in html.replace("&quot;", '"').split("&lt;a href=")[0]
    assert "<img" not in html


# --- Settings: only values shaped like an OpenRouter key are stored ----------------------


@pytest.mark.parametrize("value", ["ScalaMinoPass", "password123", "sk-or-short", "Bearer sk-or-v1-" + "a" * 64, "sk-or-v1-" + "a" * 30 + " x"])
def test_settings_rejects_values_that_are_not_openrouter_keys(qtbot, store, monkeypatch, value):
    from PyQt5.QtWidgets import QInputDialog

    from src import ui

    warned = []
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: (value, True)))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warned.append(a[2])))
    w = ui.MainWindow(store, "model")
    qtbot.addWidget(w)
    w._settings()
    assert secrets_store.get_api_key() == ""
    assert warned and "sk-or-v1-" in warned[0]


def test_settings_accepts_real_key_format():
    assert secrets_store.looks_like_openrouter_key("sk-or-v1-" + "0123456789abcdef" * 4)
    assert secrets_store.looks_like_openrouter_key("  sk-or-v1-" + "f" * 64 + "\n")
