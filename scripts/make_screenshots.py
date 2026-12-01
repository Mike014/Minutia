"""Regenerate the README screenshots from the real Minutia window.

    .\\.venv\\Scripts\\python.exe -I scripts\\make_screenshots.py

- The transcript is real: each line of a scripted demo meeting is spoken by the
  Windows Italian TTS voice and transcribed by Vosk, ASR mistakes included.
- AI notes need an OpenRouter key, so the demo uses example notes written to
  match the transcript, rendered by the app's own Markdown pipeline.
- Nothing touches real data: temporary database, in-memory keyring.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - only to run the Windows TTS with a fixed path
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "screenshots"
MODEL = ROOT / "models" / "vosk-model-small-it-0.22"

SCRIPT = [
    ("Altri", "Buongiorno a tutti, oggi dobbiamo decidere la data di rilascio della nuova versione."),
    ("Io", "Io proporrei il quindici gennaio, così abbiamo due settimane per i test."),
    ("Altri", "Va bene, ma serve qualcuno che prepari la documentazione per il supporto."),
    ("Io", "Me ne occupo io, la preparo entro venerdì."),
    ("Altri", "Perfetto. Resta da capire il budget per la campagna di lancio."),
    ("Io", "Ne parliamo con il marketing la prossima settimana."),
    ("Altri", "D'accordo, allora chiudiamo qui. Grazie a tutti."),
]

NOTES = {
    "titolo": "Data di rilascio nuova versione",
    "riassunto": "Il team ha fissato il rilascio della nuova versione al 15 gennaio, "
    "lasciando due settimane per i test. Resta aperto il budget della campagna di lancio.",
    "punti_chiave": ["Rilascio proposto per il 15 gennaio", "Due settimane dedicate ai test prima del rilascio"],
    "decisioni": ["La data di rilascio è il 15 gennaio"],
    "azioni": [
        {"chi": "Io", "cosa": "Preparare la documentazione per il supporto", "entro": "venerdì"},
        {"chi": "Io", "cosa": "Allineamento con il marketing sul budget di lancio", "entro": "prossima settimana"},
    ],
    "domande_aperte": ["Quale budget assegnare alla campagna di lancio?"],
}


def synthesize(lines: list[tuple[str, str]], folder: Path) -> list[Path]:
    """Speak each line with the Windows Italian voice into a 16 kHz mono WAV."""
    paths = [folder / f"line{i}.wav" for i in range(len(lines))]
    texts = "\n".join(f'$t.SetOutputToWaveFile("{p}", $f); $t.Speak("{text}");' for p, (_, text) in zip(paths, lines))
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$t = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$v = $t.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'it*' } | Select-Object -First 1;"
        "if ($v) { $t.SelectVoice($v.VoiceInfo.Name) };"
        "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono');"
        f"{texts} $t.Dispose()"
    )
    # Absolute path: never resolve "powershell" through PATH. Script text is built here, not from input.
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    subprocess.run([str(powershell), "-NoProfile", "-Command", ps], check=True)  # nosec B603 - fixed executable, internal script
    return paths


def transcribe(path: Path) -> tuple[str, float]:
    from src.asr import VoskStream

    stream = VoskStream(str(MODEL))
    parts = []
    with wave.open(str(path)) as w:
        duration = w.getnframes() / w.getframerate()
        while chunk := w.readframes(4000):
            r = stream.accept(chunk)
            if r and r.is_final:
                parts.append(r.text)
    last = stream.flush()
    if last:
        parts.append(last.text)
    return " ".join(parts), duration


def main() -> None:
    import keyring
    import keyring.backend

    class MemoryKeyring(keyring.backend.KeyringBackend):
        priority = 1
        data: dict = {}

        def get_password(self, service, username):
            return self.data.get((service, username))

        def set_password(self, service, username, password):
            self.data[(service, username)] = password

        def delete_password(self, service, username):
            self.data.pop((service, username), None)

    keyring.set_keyring(MemoryKeyring())  # never touch the real Credential Manager

    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication, QMessageBox

    from src import ui
    from src.store import Store
    from src.summarize import sanitize_markdown, to_markdown

    tmp = Path(tempfile.mkdtemp(prefix="minutia-shots-"))
    print("Synthesizing and transcribing the demo meeting...")
    wavs = synthesize(SCRIPT, tmp)

    store = Store(tmp / "demo.db", "0f" * 32)
    for title, when, dur in (("Retrospettiva sprint 14", "2026-11-24T10:00:00", 1830), ("Call cliente Rossi", "2026-11-27T15:30:00", 2410)):
        mid = store.new_meeting()
        store._run("UPDATE meetings SET title=?, started_at=?, duration_s=? WHERE id=?", (title, when, dur, mid))
    mid = store.new_meeting()
    store._run("UPDATE meetings SET title='Riunione 01/12 11:00', started_at='2026-12-01T11:00:00' WHERE id=?", (mid,))
    t = 0.0
    for (speaker, _), wav in zip(SCRIPT, wavs):
        text, dur = transcribe(wav)
        store.add_segment(mid, speaker, text, t, t + dur)
        print(f"  {speaker}: {text}")
        t += dur + 0.8
    store.update(mid, duration_s=t, user_notes="- chiedere al marketing il budget\n- data proposta: 15 gennaio")

    app = QApplication.instance() or QApplication([])
    ui.install_translations(app)
    app.setStyleSheet(ui.STYLE)
    win = ui.MainWindow(store, str(MODEL))
    win.resize(1100, 700)
    win.show()
    OUT.mkdir(parents=True, exist_ok=True)

    def settle():
        for _ in range(5):
            app.processEvents()

    # 1. Live recording: transcript tab, levels, partial text.
    win._load(mid)
    win.list.setCurrentRow(0)

    class Live:
        def elapsed(self):
            return t

    win.recorder, win.recording_id = Live(), mid
    win._refresh_record_btn()
    win._reload_list()
    win.timer_lbl.setText("01:02")
    win.lvl_me.setValue(15)
    win.lvl_others.setValue(70)
    win._partials = {"Io": "", "Altri": "allora ci aggiorniamo"}
    win.partial_lbl.setText("Altri: allora ci aggiorniamo…")
    win.statusBar().showMessage("Registrazione · Io: Microfono | Altri: Altoparlanti (loopback)")
    win.tabs.setCurrentIndex(0)
    settle()
    win.grab().save(str(OUT / "1-live-transcript.png"))

    # 2. AI notes after stop.
    win.recorder = win.recording_id = None
    win._refresh_record_btn()
    win.lvl_me.setValue(0)
    win.lvl_others.setValue(0)
    win.partial_lbl.clear()
    store.update(mid, notes_md=sanitize_markdown(to_markdown(NOTES)), title=NOTES["titolo"])
    win._reload_list()
    win._load(mid)
    win.privacy_lbl.setText("Privacy: solo regex")
    win.statusBar().clearMessage()
    win.tabs.setCurrentIndex(2)
    settle()
    win.grab().save(str(OUT / "2-ai-notes.png"))

    # 3. Your own notes tab.
    win.tabs.setCurrentIndex(1)
    settle()
    win.grab().save(str(OUT / "3-my-notes.png"))

    # 4. Security: confirmation before opening a link that came from the AI notes.
    def grab_dialog():
        box = app.activeModalWidget()
        if isinstance(box, QMessageBox):
            settle()
            box.grab().save(str(OUT / "4-link-confirmation.png"))
            box.reject()

    from PyQt5.QtCore import QUrl

    QTimer.singleShot(400, grab_dialog)
    win._confirm_link(QUrl("https://example.com/presentazione-q1"))

    win.close()
    store.close()
    print(f"Saved to {OUT}")


if __name__ == "__main__":
    main()
