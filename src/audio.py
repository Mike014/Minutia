"""Audio capture: microphone (you) and WASAPI loopback (the other call participants).

Output is 16 kHz mono PCM16 frames,
the format Vosk expects.
"""

from __future__ import annotations

import queue
import sys
import threading
from typing import Generator, Optional

import numpy as np

SAMPLE_RATE = 16000
BLOCK_SIZE = 4000  # 250 ms at 16 kHz


def to_pcm16(samples: np.ndarray, source_rate: int, target_rate: int = SAMPLE_RATE) -> bytes:
    """Downmix float audio to mono, resample, and return PCM16 bytes."""
    mono = samples if samples.ndim == 1 else samples.mean(axis=1)
    if source_rate != target_rate and len(mono):
        n = max(1, round(len(mono) * target_rate / source_rate))
        positions = np.arange(n, dtype=np.float64) * (len(mono) / n)
        mono = np.interp(positions, np.arange(len(mono), dtype=np.float64), mono)
    return np.clip(mono * 32767, -32768, 32767).astype(np.int16).tobytes()


def rms_level(pcm16: bytes) -> float:
    """0..1 loudness of a PCM16 frame, for the level meters."""
    if not pcm16:
        return 0.0
    data = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
    return float(min(1.0, np.sqrt(np.mean(data * data)) * 4))


class _Capture:
    """Common queue/frames plumbing."""

    def __init__(self) -> None:
        self._q: queue.Queue[bytes | None] = queue.Queue()
        self._error: BaseException | None = None
        self.device_name = ""

    def frames(self) -> Generator[bytes, None, None]:
        while True:
            frame = self._q.get()
            if frame is None:
                if self._error is not None:
                    raise RuntimeError(f"{self.device_name}: {self._error}") from self._error
                return
            yield frame


class MicCapture(_Capture):
    """Default (or selected) microphone through PortAudio."""

    def __init__(self, device: Optional[int | str] = None):
        super().__init__()
        self.device = device
        self._stream = None
        self._source_rate = SAMPLE_RATE

    def _callback(self, indata, frames, time_info, status):  # noqa: ARG002
        self._q.put(to_pcm16(indata[:, 0], self._source_rate))

    def start(self) -> None:
        import sounddevice as sd

        info = sd.query_devices(self.device, "input")
        self.device_name = str(info["name"])
        try:
            sd.check_input_settings(device=self.device, channels=1, dtype="float32", samplerate=SAMPLE_RATE)
            self._source_rate = SAMPLE_RATE
        except Exception:
            self._source_rate = int(float(info["default_samplerate"]))
        self._stream = sd.InputStream(
            samplerate=self._source_rate,
            channels=1,
            dtype="float32",
            blocksize=max(1, round(BLOCK_SIZE * self._source_rate / SAMPLE_RATE)),
            device=self.device,
            callback=self._callback,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        self._q.put(None)


class LoopbackCapture(_Capture):
    """Whatever Windows plays on the default speaker (Teams/Meet/Zoom audio)."""

    def __init__(self, source_rate: int = 48000):
        super().__init__()
        self.source_rate = source_rate
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        import soundcard as sc

        speaker = sc.default_speaker()
        if speaker is None:
            raise RuntimeError("Windows has no default audio output")
        loopback = sc.get_microphone(id=str(speaker.id), include_loopback=True)
        self.device_name = f"{speaker.name} (loopback)"
        self._running = True
        self._thread = threading.Thread(target=self._record, args=(loopback,), daemon=True, name="loopback")
        self._thread.start()

    def _record(self, loopback) -> None:
        block = max(1, round(BLOCK_SIZE * self.source_rate / SAMPLE_RATE))
        # soundcard uses WASAPI through COM, which must be initialized per thread
        # (otherwise CO_E_NOTINITIALIZED / 0x800401f0).
        ole32 = None
        if sys.platform == "win32":
            import ctypes

            ole32 = ctypes.windll.ole32
            ole32.CoInitializeEx(None, 0)
        try:
            with loopback.recorder(samplerate=self.source_rate, blocksize=block) as rec:
                while self._running:
                    self._q.put(to_pcm16(rec.record(numframes=block), self.source_rate))
        except BaseException as exc:  # noqa: BLE001 - surfaced through frames()
            self._error = exc
        finally:
            self._q.put(None)
            if ole32 is not None:
                ole32.CoUninitialize()

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        self._q.put(None)
