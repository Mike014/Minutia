"""PyQt5 main window: meeting list, live transcript, own notes, AI notes."""

from __future__ import annotations

import html
import os
from pathlib import Path

from PyQt5.QtCore import QObject, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import secrets_store, winclip
from .recorder import ME, OTHERS, MeetingRecorder, Segment
from .store import Store, fmt_time
from .summarize import NotesService, sanitize_markdown

STYLE = """
QWidget { font-family: 'Segoe UI'; font-size: 10.5pt; color: #1f2328; background: #fbfaf7; }
QListWidget { background: #f3f1ec; border: none; padding: 6px; }
QListWidget::item { padding: 8px; border-radius: 6px; }
QListWidget::item:selected { background: #e4efe2; color: #1f2328; }
QLineEdit#title { font-size: 16pt; font-weight: 600; border: none; background: transparent; }
QPushButton { padding: 7px 14px; border-radius: 6px; border: 1px solid #d0cdc4; background: #ffffff; }
QPushButton:hover { background: #f0eee8; }
QPushButton#record { background: #2f7d4a; color: white; border: none; font-weight: 600; }
QPushButton#record[recording="true"] { background: #c0392b; }
QPushButton:disabled { color: #9a978f; }
QTabWidget::pane { border: 1px solid #e3e0d8; border-radius: 6px; background: #ffffff; }
QTextBrowser, QPlainTextEdit { background: #ffffff; border: none; padding: 8px; }
QProgressBar { border: none; background: #e9e6df; height: 6px; border-radius: 3px; }
QProgressBar::chunk { background: #2f7d4a; border-radius: 3px; }
QLabel#muted { color: #6b6860; }
"""


class SafeTextBrowser(QTextBrowser):
    """QTextBrowser that never loads any resource (images, stylesheets, files).

    Notes come from an LLM and transcripts from other people's speech: both are
    untrusted. A plain QTextBrowser resolves `![](file://host/share/x.png)` by
    opening the path, and on Windows a UNC path triggers an SMB connection that
    leaks the user's NTLM hash to that host. Here every resource request is refused.
    """

    blocked: list[str]

    def __init__(self, *args):
        super().__init__(*args)
        self.blocked = []
        self.setSearchPaths([])
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)

    def loadResource(self, rtype, url):  # noqa: N802
        self.blocked.append(url.toString())
        return None


class Bridge(QObject):
    """Moves recorder callbacks (audio threads) onto the Qt thread."""

    segment = pyqtSignal(object)
    partial = pyqtSignal(str, str)
    level = pyqtSignal(str, float)
    error = pyqtSignal(str)


class NotesWorker(QObject):
    done = pyqtSignal(str, str, str)
    failed = pyqtSignal(str)

    def __init__(self, service: NotesService, transcript: str, user_notes: str):
        super().__init__()
        self.service, self.transcript, self.user_notes = service, transcript, user_notes

    def run(self) -> None:
        try:
            self.done.emit(*self.service.generate(self.transcript, self.user_notes))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self, store: Store, model_path: str):
        super().__init__()
        self.store, self.model_path = store, model_path
        self.notes_service = NotesService()
        self.recorder: MeetingRecorder | None = None
        self.recording_id: int | None = None
        self.current_id: int | None = None
        self._partials = {ME: "", OTHERS: ""}
        self._worker_thread: QThread | None = None

        self.setWindowTitle("Minutia")
        self.resize(1100, 720)
        self.bridge = Bridge()
        self.bridge.segment.connect(self._on_segment)
        self.bridge.partial.connect(self._on_partial)
        self.bridge.level.connect(self._on_level)
        self.bridge.error.connect(lambda m: self.statusBar().showMessage(f"⚠ {m}", 8000))

        # Left: meeting list
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_select)
        new_btn = QPushButton("＋ Nuova riunione")
        new_btn.clicked.connect(self._new_meeting)
        del_btn = QPushButton("Elimina")
        del_btn.clicked.connect(self._delete_meeting)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8, 8, 8, 8)
        lv.addWidget(new_btn)
        lv.addWidget(self.list, 1)
        lv.addWidget(del_btn)

        # Right: header
        self.title = QLineEdit()
        self.title.setObjectName("title")
        self.title.editingFinished.connect(self._save_title)
        self.record_btn = QPushButton("● Registra")
        self.record_btn.setObjectName("record")
        self.record_btn.clicked.connect(self._toggle_record)
        self.timer_lbl = QLabel("00:00")
        self.timer_lbl.setObjectName("muted")
        self.lvl_me, self.lvl_others = QProgressBar(), QProgressBar()
        for bar in (self.lvl_me, self.lvl_others):
            bar.setRange(0, 100)
            bar.setTextVisible(False)
            bar.setFixedWidth(90)
        header = QHBoxLayout()
        header.addWidget(self.title, 1)
        header.addWidget(QLabel("Io"))
        header.addWidget(self.lvl_me)
        header.addWidget(QLabel("Altri"))
        header.addWidget(self.lvl_others)
        header.addWidget(self.timer_lbl)
        header.addWidget(self.record_btn)

        # Tabs
        self.transcript_view = SafeTextBrowser()
        self.partial_lbl = QLabel("")
        self.partial_lbl.setObjectName("muted")
        self.partial_lbl.setWordWrap(True)
        t_tab = QWidget()
        tv = QVBoxLayout(t_tab)
        tv.addWidget(self.transcript_view, 1)
        tv.addWidget(self.partial_lbl)

        self.user_notes = QPlainTextEdit()
        self.user_notes.setPlaceholderText("Scrivi qui i tuoi appunti durante la riunione: le note AI li useranno come guida.")
        self._notes_save = QTimer(self, singleShot=True, interval=800)
        self._notes_save.timeout.connect(self._save_user_notes)
        self.user_notes.textChanged.connect(self._notes_save.start)

        self.ai_view = SafeTextBrowser()
        # LLM output is untrusted (prompt injection via the transcript is possible):
        # links are never followed automatically, only after an explicit confirmation.
        self.ai_view.setOpenLinks(False)
        self.ai_view.setOpenExternalLinks(False)
        self.ai_view.anchorClicked.connect(self._confirm_link)
        self.gen_btn = QPushButton("✨ Genera note")
        self.gen_btn.clicked.connect(self._generate)
        copy_btn = QPushButton("Copia")
        copy_btn.clicked.connect(self._copy_notes)
        export_btn = QPushButton("Esporta .md")
        export_btn.clicked.connect(self._export)
        self.privacy_lbl = QLabel("")
        self.privacy_lbl.setObjectName("muted")
        ai_tab = QWidget()
        av = QVBoxLayout(ai_tab)
        bar = QHBoxLayout()
        bar.addWidget(self.gen_btn)
        bar.addWidget(copy_btn)
        bar.addWidget(export_btn)
        settings_btn = QPushButton("⚙ Impostazioni")
        settings_btn.clicked.connect(self._settings)
        bar.addWidget(settings_btn)
        bar.addStretch(1)
        bar.addWidget(self.privacy_lbl)
        av.addLayout(bar)
        av.addWidget(self.ai_view, 1)

        self.tabs = QTabWidget()
        self.tabs.addTab(t_tab, "Trascrizione")
        self.tabs.addTab(self.user_notes, "I miei appunti")
        self.tabs.addTab(ai_tab, "Note AI")

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(16, 12, 16, 12)
        rv.addLayout(header)
        rv.addWidget(self.tabs, 1)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([260, 840])
        self.setCentralWidget(split)

        self._clock = QTimer(self, interval=500)
        self._clock.timeout.connect(self._tick)
        self._clock.start()

        if not self.notes_service.llm.enabled:
            self.statusBar().showMessage("Chiave OpenRouter mancante (Note AI → ⚙ Impostazioni): trascrizione OK, note AI disattivate.")
        self._reload_list()
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self._set_enabled(False)

    # ---- list -------------------------------------------------------------
    def _reload_list(self, select: int | None = None) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for m in self.store.meetings():
            live = " ●" if m["id"] == self.recording_id else ""
            item = QListWidgetItem(f"{m['title']}{live}\n{m['started_at'][:16].replace('T', ' ')} · {fmt_time(m['duration_s'] or 0)}")
            item.setData(Qt.UserRole, m["id"])
            self.list.addItem(item)
            if m["id"] == (select if select is not None else self.current_id):
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)

    def _new_meeting(self) -> None:
        mid = self.store.new_meeting()
        self.current_id = mid
        self._reload_list(select=mid)
        self._load(mid)

    def _delete_meeting(self) -> None:
        if self.current_id is None or self.current_id == self.recording_id:
            return
        if QMessageBox.question(self, "Elimina", "Eliminare questa riunione?") != QMessageBox.Yes:
            return
        self.store.delete(self.current_id)
        self.current_id = None
        self._reload_list()
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self._set_enabled(False)

    def _on_select(self, item: QListWidgetItem | None, _prev=None) -> None:
        if item is not None:
            self._load(item.data(Qt.UserRole))

    def _set_enabled(self, on: bool) -> None:
        for w in (self.title, self.record_btn, self.tabs):
            w.setEnabled(on)
        if not on:
            self.title.clear()

    def _load(self, mid: int) -> None:
        m = self.store.meeting(mid)
        if m is None:
            return
        self.current_id = mid
        self._set_enabled(True)
        self.title.setText(m["title"])
        self.transcript_view.clear()
        for s in self.store.segments(mid):
            self._append_segment(s["speaker"], s["text"], s["start_s"])
        self.user_notes.blockSignals(True)
        self.user_notes.setPlainText(m["user_notes"] or "")
        self.user_notes.blockSignals(False)
        self.ai_view.setMarkdown(sanitize_markdown(m["notes_md"] or "") or "_Nessuna nota ancora. Registra la riunione e premi «Genera note»._")
        self.partial_lbl.clear()
        self._refresh_record_btn()

    def _save_title(self) -> None:
        if self.current_id is not None and self.title.text().strip():
            self.store.update(self.current_id, title=self.title.text().strip())
            self._reload_list()

    def _save_user_notes(self) -> None:
        if self.current_id is not None:
            self.store.update(self.current_id, user_notes=self.user_notes.toPlainText())

    # ---- recording --------------------------------------------------------
    def _toggle_record(self) -> None:
        if self.recorder is None:
            self._start()
        else:
            self._stop()

    def _start(self) -> None:
        if self.current_id is None:
            self._new_meeting()
        if self.store.segments(self.current_id):
            # Never append a second recording to an existing transcript.
            self._new_meeting()
        self.recording_id = self.current_id
        self.recorder = MeetingRecorder(
            self.model_path,
            on_segment=self.bridge.segment.emit,
            on_partial=self.bridge.partial.emit,
            on_level=self.bridge.level.emit,
            on_error=self.bridge.error.emit,
            capture_loopback=os.getenv("CAPTURE_SYSTEM_AUDIO", "true").lower() != "false",
        )
        try:
            devices = self.recorder.start()
        except Exception as exc:  # noqa: BLE001
            self.recorder = None
            self.recording_id = None
            QMessageBox.critical(self, "Audio", str(exc))
            return
        self.statusBar().showMessage("Registrazione · " + " | ".join(devices))
        self.tabs.setCurrentIndex(0)
        self._refresh_record_btn()
        self._reload_list()

    def _stop(self) -> None:
        rec, mid = self.recorder, self.recording_id
        duration = rec.elapsed()
        rec.stop()
        self.recorder = None
        self.recording_id = None
        self.store.update(mid, duration_s=duration)
        self.lvl_me.setValue(0)
        self.lvl_others.setValue(0)
        self.partial_lbl.clear()
        self.statusBar().showMessage("Registrazione terminata", 4000)
        self._refresh_record_btn()
        self._reload_list()
        if self.current_id == mid and self.notes_service.llm.enabled and self.store.segments(mid):
            self.tabs.setCurrentIndex(2)
            self._generate()

    def _refresh_record_btn(self) -> None:
        rec = self.recorder is not None
        self.record_btn.setText("■ Stop" if rec else "● Registra")
        self.record_btn.setProperty("recording", "true" if rec else "false")
        self.record_btn.style().unpolish(self.record_btn)
        self.record_btn.style().polish(self.record_btn)
        # While recording, only the live meeting can be stopped.
        self.record_btn.setEnabled(not rec or self.current_id == self.recording_id)

    def _tick(self) -> None:
        if self.recorder is not None:
            self.timer_lbl.setText(fmt_time(self.recorder.elapsed()))
            self.lvl_me.setValue(int(self.lvl_me.value() * 0.6))
            self.lvl_others.setValue(int(self.lvl_others.value() * 0.6))
        elif self.current_id is not None:
            m = self.store.meeting(self.current_id)
            self.timer_lbl.setText(fmt_time(m["duration_s"] or 0) if m else "00:00")

    def _on_segment(self, seg: Segment) -> None:
        if self.recording_id is None:
            return
        self.store.add_segment(self.recording_id, seg.speaker, seg.text, seg.start_s, seg.end_s)
        if self.current_id == self.recording_id:
            self._append_segment(seg.speaker, seg.text, seg.start_s)

    def _on_partial(self, speaker: str, text: str) -> None:
        self._partials[speaker] = text
        live = [f"{s}: {t}…" for s, t in self._partials.items() if t]
        self.partial_lbl.setText("   ".join(live) if self.current_id == self.recording_id else "")

    def _on_level(self, speaker: str, value: float) -> None:
        bar = self.lvl_me if speaker == ME else self.lvl_others
        bar.setValue(max(bar.value(), int(value * 100)))

    def _append_segment(self, speaker: str, text: str, start_s: float) -> None:
        color = "#2f7d4a" if speaker == ME else "#2d5f9a"
        self.transcript_view.append(
            f'<p style="margin:2px 0"><span style="color:#9a978f">{fmt_time(start_s)}</span> '
            f'<b style="color:{color}">{html.escape(speaker)}</b> {html.escape(text)}</p>'
        )

    # ---- AI notes ---------------------------------------------------------
    def _generate(self) -> None:
        if self.current_id is None or self._worker_thread is not None:
            return
        transcript = self.store.transcript(self.current_id)
        if not transcript.strip():
            QMessageBox.information(self, "Note AI", "La trascrizione è vuota.")
            return
        if not self.notes_service.llm.enabled:
            QMessageBox.warning(self, "Note AI", "Imposta la chiave OpenRouter da ⚙ Impostazioni.")
            return
        mid = self.current_id
        self.gen_btn.setEnabled(False)
        self.gen_btn.setText("Generazione…")
        self._worker_thread = QThread(self)
        self._worker = NotesWorker(self.notes_service, transcript, self.user_notes.toPlainText())
        self._worker.moveToThread(self._worker_thread)
        self._worker_thread.started.connect(self._worker.run)
        self._worker.done.connect(lambda t, md, p: self._notes_ready(mid, t, md, p))
        self._worker.failed.connect(self._notes_failed)
        self._worker.done.connect(self._worker_thread.quit)
        self._worker.failed.connect(self._worker_thread.quit)
        self._worker_thread.finished.connect(self._worker_done)
        self._worker_thread.start()

    def _worker_done(self) -> None:
        self._worker_thread.deleteLater()
        self._worker_thread = None
        self.gen_btn.setEnabled(True)
        self.gen_btn.setText("✨ Genera note")

    def _notes_ready(self, mid: int, title: str, markdown: str, privacy: str) -> None:
        m = self.store.meeting(mid)
        fields = {"notes_md": markdown}
        if m and m["title"].startswith("Riunione "):  # keep titles the user typed
            fields["title"] = title
        self.store.update(mid, **fields)
        self.privacy_lbl.setText(f"Privacy: {privacy}")
        if self.current_id == mid:
            self._load(mid)
            self.tabs.setCurrentIndex(2)
        self._reload_list()

    def _notes_failed(self, msg: str) -> None:
        QMessageBox.warning(self, "Note AI", f"Generazione non riuscita:\n{msg}")

    def _current_markdown(self) -> str:
        m = self.store.meeting(self.current_id) if self.current_id is not None else None
        return (m["notes_md"] if m else "") or ""

    def _copy_notes(self) -> None:
        try:
            winclip.copy_private(self._current_markdown())
        except OSError as exc:
            self.statusBar().showMessage(f"Copia non riuscita: {exc}", 5000)
            return
        self.statusBar().showMessage("Note copiate (escluse da cronologia e sync degli appunti)", 3000)

    def _export(self) -> None:
        if self.current_id is None:
            return
        m = self.store.meeting(self.current_id)
        body = self._current_markdown() or f"# {m['title']}\n"
        body += "\n---\n\n## Trascrizione\n\n" + self.store.transcript(self.current_id).replace("\n", "  \n") + "\n"
        safe = "".join(c for c in m["title"] if c.isalnum() or c in " -_").strip() or "riunione"
        path, _ = QFileDialog.getSaveFileName(
            self, "Esporta (il file esportato NON è cifrato)", str(Path.home() / f"{safe}.md"), "Markdown (*.md)"
        )
        if path:
            Path(path).write_text(body, encoding="utf-8")
            self.statusBar().showMessage(f"Esportato in {path}", 5000)

    def _confirm_link(self, url: QUrl) -> None:
        if url.scheme() not in ("http", "https"):
            self.statusBar().showMessage(f"Link bloccato (schema non consentito): {url.scheme()}", 6000)
            return
        answer = QMessageBox.question(
            self,
            "Aprire il link?",
            "Il link arriva dalle note generate dall'AI e potrebbe non essere affidabile:\n\n"
            f"{url.toString()}\n\nAprirlo nel browser?",
        )
        if answer == QMessageBox.Yes:
            QDesktopServices.openUrl(url)

    def _settings(self) -> None:
        current = secrets_store.get_api_key()
        hint = "impostata ••••" + current[-4:] if current else "non impostata"
        value, ok = QInputDialog.getText(
            self,
            "Impostazioni",
            f"Chiave API OpenRouter ({hint}).\n"
            "Viene salvata in Gestione credenziali di Windows, mai su file.\n"
            "Lascia vuoto per rimuoverla.",
            QLineEdit.Password,
        )
        if not ok:
            return
        if value.strip() and not secrets_store.looks_like_openrouter_key(value):
            QMessageBox.warning(
                self,
                "Impostazioni",
                "Questo non sembra una chiave OpenRouter, quindi non l'ho salvata.\n\n"
                "Le chiavi iniziano con «sk-or-v1-» e sono lunghe circa 70 caratteri:\n"
                "le trovi su openrouter.ai → Keys.",
            )
            return
        secrets_store.set_api_key(value)
        self.statusBar().showMessage("Chiave salvata" if value.strip() else "Chiave rimossa", 4000)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.recorder is not None:
            self._stop()
        self._save_user_notes()
        super().closeEvent(event)


def install_translations(app: QApplication) -> None:
    """Italian labels for Qt's own dialogs (Sì/No, Annulla...)."""
    from PyQt5.QtCore import QLibraryInfo, QTranslator

    translator = QTranslator(app)
    if translator.load("qtbase_it", QLibraryInfo.location(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translator)


def run(store: Store, model_path: str) -> int:
    app = QApplication.instance() or QApplication([])
    install_translations(app)
    app.setStyleSheet(STYLE)
    win = MainWindow(store, model_path)
    win.show()
    return app.exec_()
