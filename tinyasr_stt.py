"""Offline speech-to-text with TinyASR (Telegram's on-device models).

The microphone recording never leaves this computer. The first use of a
language downloads its model pack (about 30 MB) into the pytinyasr cache;
after that recognition works fully offline.

Audio contract: 16 kHz mono float32 samples in [-1, 1], which is exactly
what app.py records. One recognition is in exactly one language, so
VOICE_LANGUAGE picks the pack: hi-IN / hi -> Hindi, en-IN / en -> English.
"""

from __future__ import annotations

import threading

SAMPLE_RATE = 16000

# VOICE_LANGUAGE value -> TinyASR language code. Hindi and English live in
# different model packs, so Hinglish speech works best with the Hindi pack.
_LANGUAGES = {
    "hi": "hi",
    "hi-in": "hi",
    "hindi": "hi",
    "en": "en",
    "en-in": "en",
    "en-us": "en",
    "english": "en",
}

_models: dict = {}
_models_lock = threading.Lock()


class SpeechError(RuntimeError):
    """User-facing speech failure; the message is safe to show as-is."""


def language_code(value: str | None) -> str:
    """Map a VOICE_LANGUAGE setting to a TinyASR language code."""
    key = (value or "en-IN").strip().lower()
    return _LANGUAGES.get(key, "en")


def _load_model(code: str):
    """Load (once per language) and cache the TinyASR model."""
    with _models_lock:
        model = _models.get(code)
        if model is not None:
            return model
        try:
            from pytinyasr import Model
        except ImportError as exc:
            raise SpeechError(
                "Voice library nahi mili. Chalao: pip install "
                "-r requirements.txt  (ya Win+H dictation use karo)"
            ) from exc
        try:
            # First call downloads the pack (~30 MB) and checks its hash;
            # later calls read the cache and need no network.
            model = Model.from_pretrained(code, threads=4)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            raise SpeechError(
                "Voice model load nahi hua. Pehli baar internet chahiye "
                f"(model download hota hai). Detail: {exc}"
            ) from exc
        _models[code] = model
        return model


def transcribe(samples, language: str | None = None) -> str:
    """Transcribe 16 kHz mono float32 samples; return the text.

    Raises SpeechError with a user-facing message on any failure,
    including empty audio or speech the model could not understand.
    """
    if samples is None or len(samples) == 0:
        raise SpeechError("Kuch suna nahi. Mic ke paas bolkar dobara try karo.")
    code = language_code(language)
    model = _load_model(code)
    try:
        result = model.transcribe(samples, code)
    except Exception as exc:  # noqa: BLE001 - shown to the user
        raise SpeechError(f"Voice error: {exc}") from exc
    text = (getattr(result, "text", "") or "").strip()
    if not text:
        raise SpeechError(
            "Awaaz samajh nahi aayi. Thoda saaf/paas se bolkar dobara try karo."
        )
    return text
