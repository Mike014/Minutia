"""Local streaming speech recognition with Vosk."""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from typing import Optional

_model_cache: dict[str, object] = {}
_model_lock = threading.Lock()


@dataclass
class AsrResult:
    text: str
    is_final: bool


def load_model(path: str):
    from vosk import Model, SetLogLevel  # type: ignore

    SetLogLevel(-1)
    if not path or not os.path.isdir(path):
        raise RuntimeError(f"Vosk model folder not found: {path!r}. Set VOSK_MODEL_PATH in .env")
    with _model_lock:
        model = _model_cache.get(path)
        if model is None:
            from pathlib import Path

            from .integrity import verify_model

            verify_model(Path(path))  # refuse a tampered model before loading native code paths
            model = Model(path)
            _model_cache[path] = model
    return model


class VoskStream:
    """One recognizer per audio channel.

    Vosk alone can wait a long time before closing an utterance, so a partial that
    stops changing for ``final_silence_ms`` is forced to a final result.
    """

    def __init__(self, model_path: str, sample_rate: int = 16000, final_silence_ms: int = 900):
        from vosk import KaldiRecognizer  # type: ignore

        self._rec = KaldiRecognizer(load_model(model_path), sample_rate)
        self.final_silence_ms = final_silence_ms
        self._partial = ""
        self._partial_since: Optional[float] = None

    def accept(self, pcm16: bytes) -> Optional[AsrResult]:
        now = time.monotonic()
        if self._rec.AcceptWaveform(pcm16):
            self._reset_watch()
            text = (json.loads(self._rec.Result()).get("text") or "").strip()
            return AsrResult(text, True) if text else None

        text = (json.loads(self._rec.PartialResult()).get("partial") or "").strip()
        if text and text != self._partial:
            self._partial, self._partial_since = text, now
        elif self._partial and self._partial_since is not None and now - self._partial_since >= self.final_silence_ms / 1000:
            return self.flush()
        return AsrResult(text, False) if text else None

    def flush(self) -> Optional[AsrResult]:
        text = (json.loads(self._rec.FinalResult()).get("text") or "").strip() or self._partial
        self._reset_watch()
        return AsrResult(text, True) if text else None

    def _reset_watch(self) -> None:
        self._partial, self._partial_since = "", None
