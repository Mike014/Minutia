"""Speech model integrity: every file must match the pinned SHA-256 manifest.

This is Minutia's counterpart of Electron's embedded ASAR integrity check: a
swapped or tampered model is refused before Vosk loads it.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

MANIFEST = Path(__file__).resolve().parent / "model_manifest.json"
# The manifest is a separate data file; in a release it sits outside the signed
# executable. Its hash is pinned here, in code, which PyInstaller compiles into the
# signed Minutia.exe: editing the manifest together with the model is detected.
# Regenerate both together when the model changes (see build_manifest below).
MANIFEST_SHA256 = "f01f86b4031fa75c624ea4ea9d75ff4c174a6485cdac06256099b21e49c81cbf"


class IntegrityError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(model_dir: Path) -> dict:
    files = {
        p.relative_to(model_dir).as_posix(): sha256_file(p)
        for p in sorted(model_dir.rglob("*"))
        if p.is_file()
    }
    return {"model": model_dir.name, "files": files}


def verify_model(model_dir: Path, manifest_path: Path = MANIFEST, manifest_sha256: str = MANIFEST_SHA256) -> None:
    """Raise IntegrityError unless model_dir matches the manifest exactly."""
    raw = manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise IntegrityError("Manifest del modello alterato (hash non corrispondente)")
    expected = json.loads(raw.decode("utf-8"))
    if not model_dir.is_dir():
        raise IntegrityError(f"Model folder not found: {model_dir}")
    actual = build_manifest(model_dir)["files"]
    missing = sorted(set(expected["files"]) - set(actual))
    extra = sorted(set(actual) - set(expected["files"]))
    changed = sorted(k for k in expected["files"] if k in actual and actual[k] != expected["files"][k])
    if missing or extra or changed:
        parts = []
        if changed:
            parts.append(f"modificati: {', '.join(changed)}")
        if missing:
            parts.append(f"mancanti: {', '.join(missing)}")
        if extra:
            parts.append(f"inattesi: {', '.join(extra)}")
        raise IntegrityError("Modello vocale non integro (" + "; ".join(parts) + ")")


if __name__ == "__main__":  # regenerate: python -I -m src.integrity <model_dir>
    import sys

    print(json.dumps(build_manifest(Path(sys.argv[1])), indent=2))
