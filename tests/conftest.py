import os
import sys
from pathlib import Path

import keyring
import keyring.backend
import keyring.errors
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FIXTURES = Path(__file__).parent / "fixtures"
VOSK_MODEL = os.getenv(
    "VOSK_MODEL_PATH",
    str(ROOT / "models" / "vosk-model-small-it-0.22"),
)
TEST_KEY = "ab" * 32

needs_model = pytest.mark.skipif(not os.path.isdir(VOSK_MODEL), reason="Vosk model not available")


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.data = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        self.data[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.data:
            raise keyring.errors.PasswordDeleteError(username)
        del self.data[(service, username)]


@pytest.fixture(autouse=True)
def memory_keyring():
    """Tests never touch the real Windows Credential Manager."""
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


@pytest.fixture
def store(tmp_path):
    from src.store import Store

    # Not closed explicitly: test windows may still tick (QTimer) during teardown.
    return Store(tmp_path / "test.db", TEST_KEY)
