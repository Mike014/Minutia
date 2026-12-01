"""Real-device test: plays the fixture through the speakers and checks the loopback
channel transcribes it. Opt-in, because it makes noise and needs audio hardware:

    $env:RUN_HARDWARE_TESTS=1; .\\.venv\\Scripts\\python.exe -m pytest tests/test_hardware.py -v
"""

import os
import sys
import time
import winsound

import pytest

from conftest import FIXTURES, VOSK_MODEL, needs_model
from src.recorder import OTHERS, MeetingRecorder

pytestmark = [
    needs_model,
    pytest.mark.skipif(os.getenv("RUN_HARDWARE_TESTS") != "1", reason="set RUN_HARDWARE_TESTS=1"),
    pytest.mark.skipif(sys.platform != "win32", reason="Windows only"),
]


def test_clipboard_copy_is_excluded_from_history_and_sync():
    """Overwrites the real clipboard, so it lives with the opt-in hardware tests."""
    from src import winclip

    winclip.copy_private("minutia clipboard test")
    assert all(winclip.has_private_formats().values())


def test_loopback_pipeline_transcribes_played_audio():
    segments, errors, levels = [], [], []
    r = MeetingRecorder(
        VOSK_MODEL,
        on_segment=segments.append,
        on_partial=lambda s, t: None,
        on_level=lambda s, v: levels.append((s, v)),
        on_error=errors.append,
        capture_loopback=True,
    )
    r.start()
    # Wait until the loopback stream actually delivers frames before playing.
    deadline = time.monotonic() + 10
    while not any(s == OTHERS for s, _ in levels) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert any(s == OTHERS for s, _ in levels), "loopback never started"
    time.sleep(0.3)
    winsound.PlaySound(str(FIXTURES / "frase_it.wav"), winsound.SND_FILENAME)  # blocking
    time.sleep(1.5)
    r.stop()

    assert errors == []
    heard = " ".join(s.text for s in segments if s.speaker == OTHERS)
    assert max(v for s, v in levels if s == OTHERS) > 0.05, "loopback captured silence (volume muted?)"
    hits = [w for w in ("buongiorno", "budget", "progetto", "presentazione") if w in heard]
    assert len(hits) >= 3, heard
