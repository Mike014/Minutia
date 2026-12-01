import queue
import threading

import numpy as np
import pytest

from src import recorder as rec_mod
from src.asr import AsrResult
from src.recorder import ME, OTHERS, MeetingRecorder


class FakeCapture:
    def __init__(self, *a, **kw):
        self.q = queue.Queue()
        self.device_name = "fake"

    def start(self):
        pass

    def stop(self):
        self.q.put(None)

    def frames(self):
        while (f := self.q.get()) is not None:
            yield f


class FailingCapture(FakeCapture):
    def start(self):
        raise OSError("device busy")


class FakeStream:
    """Each frame's bytes decide the result: b'P:x' partial, b'F:x' final."""

    def __init__(self, *a, **kw):
        self.pending = ""

    def accept(self, frame):
        kind, _, text = frame.decode().partition(":")
        if kind == "P":
            self.pending = text
            return AsrResult(text, False)
        if kind == "F":
            self.pending = ""
            return AsrResult(text, True)
        return None

    def flush(self):
        text, self.pending = self.pending, ""
        return AsrResult(text, True) if text else None


@pytest.fixture
def events(monkeypatch):
    monkeypatch.setattr(rec_mod, "VoskStream", FakeStream)
    monkeypatch.setattr(rec_mod, "rms_level", lambda f: 0.5)
    ev = {"segments": [], "partials": [], "levels": [], "errors": []}
    lock = threading.Lock()

    def add(key):
        def f(*args):
            with lock:
                ev[key].append(args if len(args) > 1 else args[0])
        return f

    ev["cb"] = dict(on_segment=add("segments"), on_partial=add("partials"), on_level=add("levels"), on_error=add("errors"))
    return ev


def test_segments_are_attributed_by_channel(monkeypatch, events):
    caps = {}

    def make(name):
        def factory(*a, **kw):
            caps[name] = FakeCapture()
            return caps[name]
        return factory

    monkeypatch.setattr(rec_mod, "MicCapture", make(ME))
    monkeypatch.setattr(rec_mod, "LoopbackCapture", make(OTHERS))
    r = MeetingRecorder("m", **events["cb"])
    assert r.start() == [f"{ME}: fake", f"{OTHERS}: fake"]
    caps[ME].q.put(b"P:ciao")
    caps[ME].q.put(b"F:ciao a tutti")
    caps[OTHERS].q.put(b"F:buongiorno")
    caps[OTHERS].q.put(b"P:frase interrotta")
    r.stop()

    segs = {(s.speaker, s.text) for s in events["segments"]}
    assert segs == {(ME, "ciao a tutti"), (OTHERS, "buongiorno"), (OTHERS, "frase interrotta")}
    assert all(s.end_s >= s.start_s >= 0 for s in events["segments"])
    assert (ME, "ciao") in events["partials"]
    assert events["errors"] == []
    assert not r.running


def test_mic_only_mode(monkeypatch, events):
    monkeypatch.setattr(rec_mod, "MicCapture", FakeCapture)
    monkeypatch.setattr(rec_mod, "LoopbackCapture", lambda: pytest.fail("loopback should not start"))
    r = MeetingRecorder("m", capture_loopback=False, **events["cb"])
    assert r.start() == [f"{ME}: fake"]
    r.stop()


def test_one_failing_channel_is_reported_other_keeps_working(monkeypatch, events):
    monkeypatch.setattr(rec_mod, "MicCapture", FakeCapture)
    monkeypatch.setattr(rec_mod, "LoopbackCapture", FailingCapture)
    r = MeetingRecorder("m", **events["cb"])
    assert r.start() == [f"{ME}: fake"]
    assert any("device busy" in e for e in events["errors"])
    r.stop()


def test_all_channels_failing_raises(monkeypatch, events):
    monkeypatch.setattr(rec_mod, "MicCapture", FailingCapture)
    monkeypatch.setattr(rec_mod, "LoopbackCapture", FailingCapture)
    r = MeetingRecorder("m", **events["cb"])
    with pytest.raises(RuntimeError, match="Nessun canale"):
        r.start()
    assert not r.running


def test_capture_crash_mid_stream_is_reported(monkeypatch, events):
    class Crashing(FakeCapture):
        def frames(self):
            yield b"P:parziale"
            raise RuntimeError("cavo staccato")

    monkeypatch.setattr(rec_mod, "MicCapture", Crashing)
    r = MeetingRecorder("m", capture_loopback=False, **events["cb"])
    r.start()
    r.stop()
    assert any("cavo staccato" in e for e in events["errors"])
    assert [s.text for s in events["segments"]] == ["parziale"]  # partial not lost
