import sys
import wave
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture
def isolated_models(tmp_path, monkeypatch):
    """Exercise real model discovery without depending on the developer's downloads."""
    import huz_subtitle.web as web

    monkeypatch.setattr(web, "BASE_DIR", tmp_path)
    monkeypatch.setattr(web, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(web, "_hf_hub_cache_dirs", lambda: [tmp_path / "hub"])
    monkeypatch.delenv("MSUB_WORKSPACE", raising=False)
    for keys in web._MODEL_ENV_KEYS.values():
        for key in keys:
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def wav_16k_mono(tmp_path: Path) -> Path:
    """Two seconds of 16 kHz mono s16 silence (matches the backend fast path)."""
    path = tmp_path / "audio.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 16000 * 2)
    return path
