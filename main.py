"""Minutia: private meeting notes (local transcription + AI summary)."""

from __future__ import annotations

import os
import subprocess  # nosec B404 - used only for the fixed isolated-mode relaunch
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent


def ensure_isolated() -> None:
    """Re-launch in Python isolated mode (-I) when started as a plain script.

    Isolated mode ignores PYTHONPATH, PYTHONSTARTUP, PYTHONHOME and the user
    site-packages, and does not put the current directory on sys.path. This closes
    the same hole Electron's EnableNodeOptionsEnvironmentVariable fuse leaves open:
    code injection through environment variables. A frozen (PyInstaller) build
    already ignores these variables.
    """
    if FROZEN or sys.flags.isolated:
        return
    # nosec B603 - fixed argv: this interpreter, -I, this script; no shell
    sys.exit(subprocess.call([sys.executable, "-I", str(Path(__file__).resolve()), *sys.argv[1:]]))  # nosec B603


# Environment variables that make Qt load code (plugins, QML modules, OpenGL DLLs)
# from an arbitrary folder. Python's -I does not cover them.
QT_CODE_PATH_VARS = (
    "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QML_IMPORT_PATH",
    "QML2_IMPORT_PATH",
    "QT_OPENGL_DLL",
    "QT_QPA_PLATFORMTHEME",
    "QT_STYLE_OVERRIDE",
    "QT_QUICK_CONTROLS_STYLE_PATH",
    "QT_WEBENGINE_CHROMIUM_FLAGS",
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "QT_DEBUG_PLUGINS",
)

# The only settings .env may set. Anything else in .env is ignored.
ENV_ALLOWLIST = frozenset({
    "OPENROUTER_API_KEY",  # only to migrate it into Credential Manager
    "OPENROUTER_MODEL",
    "OPENROUTER_BASE_URL",
    "VOSK_MODEL_PATH",
    "CAPTURE_SYSTEM_AUDIO",
    "MINUTIA_DB",
})


def scrub_qt_environment(environ=os.environ) -> list[str]:
    """Remove Qt code-loading variables before PyQt5 is imported.

    In a frozen build PyInstaller's runtime hook sets QT_PLUGIN_PATH and
    QML2_IMPORT_PATH to folders inside the bundle: those values are kept.
    """
    bundle = os.path.normcase(getattr(sys, "_MEIPASS", "\0"))
    removed = []
    for name in QT_CODE_PATH_VARS:
        value = environ.get(name)
        if value is None:
            continue
        if FROZEN and all(os.path.normcase(p).startswith(bundle) for p in value.split(os.pathsep) if p):
            continue
        del environ[name]
        removed.append(name)
    return removed


def load_env_file(path: Path, environ=os.environ) -> list[str]:
    """Load allow-listed, non-secret settings from .env. Returns ignored keys."""
    from dotenv import dotenv_values

    ignored = []
    for key, value in dotenv_values(path).items():
        if key not in ENV_ALLOWLIST:
            ignored.append(key)
            continue
        if value is not None and key not in environ:
            environ[key] = value
    return ignored


def data_dir() -> Path:
    if FROZEN:
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Minutia"
    return ROOT / "data"


def main() -> int:
    sys.path.insert(0, str(ROOT))  # -I drops the script folder from sys.path

    removed = scrub_qt_environment()  # must run before PyQt5 is imported
    env_path = ROOT / ".env"
    ignored = load_env_file(env_path)  # existing environment variables win over .env
    for name in removed:
        print(f"Ignored {name}: Qt code-loading variables are not allowed.")
    for name in ignored:
        print(f"Ignored {name} in .env: not an allowed setting.")

    from src import secrets_store
    from src.paths import UnsafePath, require_local_path
    from src.store import DatabaseLocked, Store
    from src.ui import run

    try:
        db_path = require_local_path(os.getenv("MINUTIA_DB", str(data_dir() / "minutia.db")), "MINUTIA_DB")
        model = str(
            require_local_path(os.getenv("VOSK_MODEL_PATH", str(ROOT / "models" / "vosk-model-small-it-0.22")), "VOSK_MODEL_PATH")
        )
        secrets_store.require_secure_backend()
        moved = secrets_store.migrate_api_key_from_env(env_path, os.environ.pop("OPENROUTER_API_KEY", ""))
        if moved:
            print("OPENROUTER_API_KEY moved from .env to Windows Credential Manager.")
        store = Store(db_path, secrets_store.get_or_create_db_key())
    except (DatabaseLocked, secrets_store.InsecureKeyring, UnsafePath) as exc:
        from PyQt5.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance() or QApplication([])  # noqa: F841
        QMessageBox.critical(None, "Minutia", str(exc))
        return 1
    return run(store, model)


if __name__ == "__main__":
    ensure_isolated()
    sys.exit(main())
