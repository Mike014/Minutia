"""Runs mic + loopback capture, each with its own Vosk stream, and reports segments."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .asr import VoskStream
from .audio import LoopbackCapture, MicCapture, rms_level

ME = "Io"
OTHERS = "Altri"


@dataclass
class Segment:
    speaker: str
    text: str
    start_s: float
    end_s: float


class MeetingRecorder:
    """Speaker attribution is by channel: mic = you, loopback = everyone else.

    With speakers instead of headphones the mic also hears the others, so some of
    their speech can show up twice; use headphones for clean transcripts.
    """

    def __init__(
        self,
        model_path: str,
        on_segment: Callable[[Segment], None],
        on_partial: Callable[[str, str], None],
        on_level: Callable[[str, float], None],
        on_error: Callable[[str], None],
        capture_loopback: bool = True,
    ):
        self.model_path = model_path
        self.on_segment, self.on_partial, self.on_level, self.on_error = on_segment, on_partial, on_level, on_error
        self.capture_loopback = capture_loopback
        self._captures: list = []
        self._threads: list[threading.Thread] = []
        self._t0 = 0.0
        self.running = False

    def start(self) -> list[str]:
        """Start capturing. Returns the device names in use."""
        self._t0 = time.monotonic()
        self.running = True
        channels: list[tuple[str, object]] = [(ME, MicCapture())]
        if self.capture_loopback:
            channels.append((OTHERS, LoopbackCapture()))
        names = []
        for speaker, cap in channels:
            try:
                stream = VoskStream(self.model_path)
                cap.start()
            except Exception as exc:  # noqa: BLE001
                self.on_error(f"{speaker}: impossibile avviare l'audio ({exc})")
                continue
            names.append(f"{speaker}: {cap.device_name}")
            self._captures.append(cap)
            t = threading.Thread(target=self._pump, args=(speaker, cap, stream), daemon=True, name=f"asr-{speaker}")
            self._threads.append(t)
            t.start()
        if not self._captures:
            self.running = False
            raise RuntimeError("Nessun canale audio disponibile")
        return names

    def stop(self) -> None:
        self.running = False
        for cap in self._captures:
            cap.stop()
        for t in self._threads:
            t.join(timeout=5)
        self._captures.clear()
        self._threads.clear()

    def elapsed(self) -> float:
        return time.monotonic() - self._t0 if self.running else 0.0

    def _pump(self, speaker: str, cap, stream: VoskStream) -> None:
        utterance_start: Optional[float] = None
        try:
            for frame in cap.frames():
                self.on_level(speaker, rms_level(frame))
                res = stream.accept(frame)
                if res is None:
                    continue
                now = time.monotonic() - self._t0
                if utterance_start is None:
                    utterance_start = max(0.0, now - 1.0)
                if res.is_final:
                    self.on_segment(Segment(speaker, res.text, utterance_start, now))
                    self.on_partial(speaker, "")
                    utterance_start = None
                else:
                    self.on_partial(speaker, res.text)
        except Exception as exc:  # noqa: BLE001
            self.on_error(f"{speaker}: {exc}")
        last = stream.flush()
        if last:
            now = time.monotonic() - self._t0
            self.on_segment(Segment(speaker, last.text, utterance_start or now, now))
        self.on_partial(speaker, "")
