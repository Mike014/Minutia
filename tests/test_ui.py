"""UI flows with pytest-qt. Audio and LLM are replaced by fakes."""

import pytest
from PyQt5.QtWidgets import QFileDialog, QMessageBox

from src import ui
from src.recorder import ME, OTHERS, Segment


class FakeRecorder:
    last = None

    def __init__(self, model_path, on_segment, on_partial, on_level, on_error, capture_loopback=True):
        self.cb = dict(seg=on_segment, partial=on_partial, level=on_level, error=on_error)
        self.running = False
        FakeRecorder.last = self

    def start(self):
        self.running = True
        return [f"{ME}: mic", f"{OTHERS}: loopback"]

    def stop(self):
        self.running = False

    def elapsed(self):
        return 42.0


class FakeLLM:
    enabled = True


class FakeNotes:
    calls = []

    def __init__(self):
        self.llm = FakeLLM()

    def generate(self, transcript, user_notes):
        FakeNotes.calls.append((transcript, user_notes))
        return "Titolo AI", "# Titolo AI\n\nRiassunto.\n", "solo regex"


@pytest.fixture
def win(qtbot, store, monkeypatch):
    FakeNotes.calls = []
    monkeypatch.setattr(ui, "MeetingRecorder", FakeRecorder)
    monkeypatch.setattr(ui, "NotesService", FakeNotes)
    for name in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: None))
    w = ui.MainWindow(store, "model")
    qtbot.addWidget(w)
    return w


def test_empty_state(win):
    assert win.list.count() == 0
    assert not win.record_btn.isEnabled()


def test_full_recording_flow(win, qtbot, store):
    win._new_meeting()
    win.record_btn.click()
    assert win.recorder is not None
    assert "Stop" in win.record_btn.text()

    r = FakeRecorder.last
    r.cb["partial"](ME, "sto parl")
    assert "sto parl" in win.partial_lbl.text()
    r.cb["seg"](Segment(ME, "ciao a tutti", 0.0, 1.0))
    r.cb["seg"](Segment(OTHERS, "buongiorno", 1.5, 2.0))
    r.cb["level"](ME, 0.8)
    assert win.lvl_me.value() == 80
    assert "buongiorno" in win.transcript_view.toPlainText()

    win.user_notes.setPlainText("ricordare il budget")
    win.record_btn.click()  # stop -> auto-generate
    qtbot.waitUntil(lambda: win._worker_thread is None, timeout=3000)

    mid = win.current_id
    m = store.meeting(mid)
    assert m["duration_s"] == 42.0
    assert m["title"] == "Titolo AI"
    assert m["notes_md"].startswith("# Titolo AI")
    assert len(store.segments(mid)) == 2
    transcript, notes = FakeNotes.calls[0]
    assert "Io: ciao a tutti" in transcript and notes == "ricordare il budget"
    assert win.tabs.currentIndex() == 2


def test_user_title_is_not_overwritten_by_ai(win, qtbot, store):
    win._new_meeting()
    win.title.setText("Riunione con cliente X")
    win.title.setText("Kickoff cliente")
    win._save_title()
    win.record_btn.click()
    FakeRecorder.last.cb["seg"](Segment(ME, "ok", 0, 1))
    win.record_btn.click()
    qtbot.waitUntil(lambda: win._worker_thread is None, timeout=3000)
    assert store.meeting(win.current_id)["title"] == "Kickoff cliente"


def test_recording_again_creates_new_meeting(win, qtbot, store):
    win._new_meeting()
    first = win.current_id
    win.record_btn.click()
    FakeRecorder.last.cb["seg"](Segment(ME, "uno", 0, 1))
    win.record_btn.click()
    qtbot.waitUntil(lambda: win._worker_thread is None, timeout=3000)
    win.record_btn.click()
    assert win.recording_id != first
    assert [s["text"] for s in store.segments(first)] == ["uno"]
    win.record_btn.click()


def test_segments_go_to_recording_meeting_while_viewing_another(win, store):
    win._new_meeting()
    other = win.current_id
    win._new_meeting()
    live = win.current_id
    win.record_btn.click()
    win._load(other)
    assert not win.record_btn.isEnabled()  # can't stop from another meeting
    FakeRecorder.last.cb["seg"](Segment(ME, "in diretta", 0, 1))
    assert store.segments(live)[0]["text"] == "in diretta"
    assert store.segments(other) == []
    assert "in diretta" not in win.transcript_view.toPlainText()
    win._load(live)
    win.record_btn.click()


def test_user_notes_autosave(win, qtbot, store):
    win._new_meeting()
    win.user_notes.setPlainText("appunto")
    qtbot.waitUntil(lambda: store.meeting(win.current_id)["user_notes"] == "appunto", timeout=2000)


def test_delete_meeting(win, store, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    win._new_meeting()
    mid = win.current_id
    win._delete_meeting()
    assert store.meeting(mid) is None
    assert win.list.count() == 0


def test_cannot_delete_meeting_being_recorded(win, store, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    win._new_meeting()
    win.record_btn.click()
    win._delete_meeting()
    assert store.meeting(win.recording_id) is not None
    win.record_btn.click()


def test_generate_on_empty_transcript_does_nothing(win):
    win._new_meeting()
    win._generate()
    assert FakeNotes.calls == []


def test_export_writes_notes_and_transcript(win, qtbot, store, tmp_path, monkeypatch):
    win._new_meeting()
    win.record_btn.click()
    FakeRecorder.last.cb["seg"](Segment(OTHERS, "parola", 3, 4))
    win.record_btn.click()
    qtbot.waitUntil(lambda: win._worker_thread is None, timeout=3000)
    out = tmp_path / "out.md"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out), "")))
    win._export()
    body = out.read_text(encoding="utf-8")
    assert body.startswith("# Titolo AI")
    assert "## Trascrizione" in body and "Altri: parola" in body


def test_close_while_recording_stops_and_saves(win, store):
    win._new_meeting()
    win.record_btn.click()
    mid = win.recording_id
    win.close()
    assert win.recorder is None
    assert store.meeting(mid)["duration_s"] == 42.0
