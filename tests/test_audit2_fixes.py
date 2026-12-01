"""Regression tests for the findings of security audit #2 (see SECURITY.md §5)."""

import os
import sqlite3 as plain_sqlite
import ssl

import httpx
import pytest

from conftest import TEST_KEY


# --- B1. TLS trust and proxies cannot come from the environment ------------------------


def _capture_post(monkeypatch, memory_keyring):
    from src import summarize

    memory_keyring.set_password("Minutia", "openrouter-api-key", "k")
    seen = {}

    def post(url, **kw):
        seen.update(kw)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]}, request=httpx.Request("POST", url))

    monkeypatch.setattr(summarize.httpx, "post", post)
    return summarize, seen


def test_request_ignores_environment_and_pins_cas(monkeypatch, memory_keyring):
    import certifi

    summarize, seen = _capture_post(monkeypatch, memory_keyring)
    summarize.OpenRouter().chat_json("s", "u")
    assert seen["trust_env"] is False
    assert seen["follow_redirects"] is False
    ctx = seen["verify"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
    pinned = ssl.create_default_context(cafile=certifi.where())
    assert len(ctx.get_ca_certs()) == len(pinned.get_ca_certs())


def test_env_ca_and_proxy_have_no_effect_on_real_client(monkeypatch, tmp_path):
    """Same settings as the app's request, on a real httpx client: env is ignored."""
    from src.summarize import tls_context

    bogus = tmp_path / "evil_ca.pem"
    bogus.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    monkeypatch.setenv("SSL_CERT_FILE", str(bogus))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")

    with pytest.raises(ssl.SSLError):
        httpx.Client()  # sanity: by default httpx would load the attacker's CA file
    client = httpx.Client(trust_env=False, verify=tls_context())
    assert client._mounts == {}  # no proxy picked up
    client.close()


# --- B2. No network paths from the environment ------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        r"\\attacker.invalid\share\minutia.db",
        "//attacker.invalid/share/minutia.db",
        r"\\?\UNC\attacker.invalid\share\db",
        r"\\.\pipe\x",
        "file://attacker.invalid/share/db",
        r"\/attacker.invalid\share",
    ],
)
def test_network_paths_refused(value):
    from src.paths import UnsafePath, require_local_path

    with pytest.raises(UnsafePath):
        require_local_path(value, "MINUTIA_DB")


@pytest.mark.parametrize("value", [r"C:\Users\x\minutia.db", "data/minutia.db", r"D:\models\vosk"])
def test_local_paths_allowed(value, monkeypatch):
    from src import paths

    monkeypatch.setattr(paths, "_drive_is_remote", lambda d: False)
    assert str(paths.require_local_path(value, "X")) == str(paths.Path(value))


def test_mapped_network_drive_refused(monkeypatch):
    from src import paths

    monkeypatch.setattr(paths, "_drive_is_remote", lambda d: d.upper() == "Z:")
    with pytest.raises(paths.UnsafePath, match="unità di rete"):
        paths.require_local_path(r"Z:\minutia.db", "MINUTIA_DB")


def test_unc_check_happens_before_any_filesystem_access(monkeypatch):
    """The string is rejected without os.stat / open ever seeing it."""
    from src import paths

    touched = []
    monkeypatch.setattr(os, "stat", lambda *a, **k: touched.append(a) or pytest.fail("filesystem touched"))
    with pytest.raises(paths.UnsafePath):
        paths.require_local_path(r"\\attacker.invalid\share\x", "MINUTIA_DB")
    assert touched == []


def test_app_refuses_to_start_with_unc_db(tmp_path, monkeypatch):
    import main
    from src import secrets_store

    shown = []
    monkeypatch.setattr(main, "ROOT", tmp_path)
    monkeypatch.setenv("MINUTIA_DB", r"\\attacker.invalid\share\minutia.db")
    monkeypatch.setattr(secrets_store, "require_secure_backend", lambda: None)
    from PyQt5.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a: shown.append(a[2])))
    monkeypatch.setattr("src.ui.run", lambda *a: pytest.fail("app must not start"))
    assert main.main() == 1
    assert "rete" in shown[0]


# --- B3. Markdown sanitizer: allow-list ------------------------------------------------------


@pytest.mark.parametrize(
    "md",
    [
        "![x](file://attacker.invalid/s/x.png)",
        "![x][r]\n\n[r]: file://attacker.invalid/s/x.png",
        "![x][r]\n\n[r]: <file://attacker.invalid/s/x.png> \"title\"",
        "![x](file://attacker.invalid/s/(a).png)",
        '![x](file://attacker.invalid/s/x.png "t")',
        "[doc](\\\\attacker.invalid\\share\\doc)",
        "[doc](file://attacker.invalid/share/doc)",
        "[doc][r]\n\n[r]: file://attacker.invalid/x",
        "<file://attacker.invalid/s/x.png>",
        "<img src='file://attacker.invalid/x'>",
        "[a](javascript:alert(1))",
    ],
)
def test_sanitizer_removes_every_non_web_reference(md):
    from src.summarize import sanitize_markdown

    out = sanitize_markdown(md)
    assert "attacker.invalid" not in out and "javascript:" not in out, out


def test_sanitizer_keeps_web_links_and_formatting():
    from src.summarize import sanitize_markdown

    md = "# Titolo\n\n- **grassetto** e _corsivo_\n- vedi [docs](https://example.org/a_(b)) e [x](http://example.com)\n"
    assert sanitize_markdown(md) == md


# --- B4. Identifier quoting in the migration ---------------------------------------------


def test_hostile_table_names_are_quoted(tmp_path):
    from src.store import Store, _quote_identifier

    assert _quote_identifier('a"b') == '"a""b"'
    with pytest.raises(ValueError):
        _quote_identifier("a\x00b")

    db = tmp_path / "old.db"
    conn = plain_sqlite.connect(db)
    conn.executescript(
        "CREATE TABLE meetings (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, started_at TEXT NOT NULL,"
        " duration_s REAL DEFAULT 0, user_notes TEXT DEFAULT '', notes_md TEXT DEFAULT '');"
        'CREATE TABLE "x"" ; DROP TABLE meetings; --" (v);'
        'INSERT INTO "x"" ; DROP TABLE meetings; --" VALUES (1);'
    )
    conn.execute("INSERT INTO meetings(title, started_at) VALUES ('kept', '2026-01-01')")
    conn.commit()
    conn.close()

    s = Store(db, TEST_KEY)  # migration counts rows of the hostile table without breaking
    assert s.meetings()[0]["title"] == "kept"
    s.close()


def test_bandit_exceptions_are_justified():
    """Every nosec must say why: no blanket suppressions."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in [root / "main.py", *(root / "src").glob("*.py")]:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "nosec" in line:
                assert re.search(r"nosec B\d{3}", line), f"{path.name}: nosec without a rule id: {line.strip()}"
