import json
import sys
import types
import wave

import numpy as np
import pytest

from conftest import FIXTURES, VOSK_MODEL, needs_model
from src.audio import SAMPLE_RATE, rms_level, to_pcm16


def test_to_pcm16_resamples_and_downmixes():
    stereo = np.ones((48000, 2), dtype=np.float32) * 0.5
    pcm = to_pcm16(stereo, 48000)
    data = np.frombuffer(pcm, dtype=np.int16)
    assert len(data) == SAMPLE_RATE
    assert abs(int(data[0]) - 16383) <= 1


def test_to_pcm16_clips():
    data = np.frombuffer(to_pcm16(np.array([2.0, -2.0], dtype=np.float32), SAMPLE_RATE), dtype=np.int16)
    assert data.tolist() == [32767, -32768]


def test_to_pcm16_empty():
    assert to_pcm16(np.zeros(0, dtype=np.float32), 48000) == b""


def test_rms_level():
    assert rms_level(b"") == 0.0
    assert rms_level(b"\x00\x00" * 100) == 0.0
    loud = np.full(100, 30000, dtype=np.int16).tobytes()
    assert rms_level(loud) == 1.0


# --- VoskStream logic with a fake recognizer -------------------------------------------


class FakeRecognizer:
    """Returns scripted partials; never finalizes on its own."""

    def __init__(self, model, rate):
        self.partials = []
        self.final_text = ""

    def AcceptWaveform(self, data):  # noqa: N802
        return False

    def PartialResult(self):  # noqa: N802
        return json.dumps({"partial": self.partials.pop(0) if self.partials else self.last})

    def FinalResult(self):  # noqa: N802
        return json.dumps({"text": self.final_text})

    def Result(self):  # noqa: N802
        return json.dumps({"text": ""})


@pytest.fixture
def fake_vosk(monkeypatch):
    mod = types.SimpleNamespace(KaldiRecognizer=FakeRecognizer, Model=lambda p: object(), SetLogLevel=lambda n: None)
    monkeypatch.setitem(sys.modules, "vosk", mod)
    from src import asr

    monkeypatch.setattr(asr, "load_model", lambda p: object())
    return asr


def test_stalled_partial_is_forced_to_final(fake_vosk, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(fake_vosk.time, "monotonic", lambda: clock[0])
    s = fake_vosk.VoskStream("x", final_silence_ms=900)
    s._rec.partials = ["ciao", "ciao a tutti"]
    s._rec.last = "ciao a tutti"
    s._rec.final_text = "ciao a tutti"
    assert s.accept(b"") == fake_vosk.AsrResult("ciao", False)
    assert s.accept(b"").text == "ciao a tutti"
    clock[0] = 0.5
    assert s.accept(b"").is_final is False  # unchanged, but not long enough
    clock[0] = 1.0
    res = s.accept(b"")
    assert res == fake_vosk.AsrResult("ciao a tutti", True)


def test_flush_falls_back_to_last_partial(fake_vosk):
    s = fake_vosk.VoskStream("x")
    s._rec.partials = ["mezza frase"]
    s.accept(b"")
    assert s.flush() == fake_vosk.AsrResult("mezza frase", True)
    assert s.flush() is None


def test_missing_model_folder_gives_clear_error():
    from src.asr import load_model

    with pytest.raises(RuntimeError, match="VOSK_MODEL_PATH"):
        load_model(r"C:\non\esiste")


# --- Real Vosk model on a recorded Italian sentence ------------------------------------


@needs_model
def test_real_vosk_transcribes_italian_fixture():
    from src.asr import VoskStream

    stream = VoskStream(VOSK_MODEL)
    out = []
    with wave.open(str(FIXTURES / "frase_it.wav")) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        while chunk := w.readframes(4000):
            r = stream.accept(chunk)
            if r and r.is_final:
                out.append(r.text)
    last = stream.flush()
    if last:
        out.append(last.text)
    text = " ".join(out)
    for word in ("buongiorno", "budget", "progetto", "presentazione", "venerdì"):
        assert word in text, text
