"""Offline, bounded microphone turns. Only finalized speech may start work."""
import os
from pathlib import Path
import queue
import re
import threading

MODEL = Path(__file__).resolve().parent / ".venv" / "voice-base"
RATE = 16000


def control(text):
    phrase = re.sub(r"[^\w\s\u0900-\u097f]", "", text.lower()).strip(" ।")
    groups = {
        "stop": ("stop", "cancel", "cancel karo", "ruko", "ruk jao", "रुको", "रोको", "बंद करो", "कैंसल करो", "स्टॉप"),
        "pause": ("pause", "pause karo", "पॉज़", "पॉज करो"),
        "resume": ("resume", "continue", "jaari rakho", "जारी रखो", "फिर से शुरू करो"),
        "mute": ("mic off", "stop listening", "mic band karo", "माइक बंद करो"),
    }
    return next((k for k, phrases in groups.items() if phrase in phrases), None)


def load_model():
    from faster_whisper import WhisperModel
    if not (MODEL / "model.bin").exists():
        from huggingface_hub import snapshot_download
        snapshot_download("Systran/faster-whisper-base", local_dir=MODEL,
                          allow_patterns=["model.bin", "config.json", "tokenizer.json", "vocabulary.txt"])
    return WhisperModel(str(MODEL), device="cpu", compute_type="int8", cpu_threads=4,
                        local_files_only=True)


def decode(model, samples):
    language = os.getenv("DESKPILOT_SPEECH", "auto").lower()
    segments, _ = model.transcribe(
        samples, beam_size=1, language=language if language in ("hi", "en") else None,
        condition_on_previous_text=False, vad_filter=True,
        vad_parameters={"min_speech_duration_ms": 180, "min_silence_duration_ms": 350})
    return " ".join(s.text.strip() for s in segments
                    if s.no_speech_prob < .65 and s.avg_logprob > -1).strip()


class Turns:
    """100 ms mono blocks. Drop long utterances rather than executing fragments."""
    def __init__(self):
        self.blocks = []
        self.quiet = 0
        self.overlong = False

    def feed(self, block, voiced):
        self.quiet = 0 if voiced else self.quiet + 1
        if self.overlong:
            if self.quiet >= 8:
                self.overlong = False
            return None
        if not self.blocks and not voiced:
            return None
        self.blocks.append(block)
        if len(self.blocks) >= 200:
            self.blocks = []
            self.overlong = True
            return "discard", []
        if self.quiet >= 8:
            blocks, self.blocks = self.blocks, []
            return "final", blocks
        if len(self.blocks) % 10 == 0 and self.quiet < 3:
            return "partial", self.blocks.copy()
        return None


def listen(stop, post):
    import numpy as np
    import sounddevice as sd
    model = load_model()
    if stop.is_set():
        return
    blocks = queue.Queue(maxsize=40)
    overflow = threading.Event()

    def receive(data, frames, clock, status):
        if status.input_overflow:
            overflow.set()
        try:
            blocks.put_nowait(data[:, 0].copy())
        except queue.Full:
            overflow.set()

    turns = Turns()
    with sd.InputStream(samplerate=RATE, channels=1, dtype="float32",
                        blocksize=RATE//10, callback=receive):
        post("ready", "")
        while not stop.is_set():
            block = blocks.get(timeout=2)
            if overflow.is_set():
                raise RuntimeError("Audio buffer overflow")
            event = turns.feed(block, np.mean(block * block) > .000025)
            if event is None:
                continue
            kind, audio = event
            if kind == "discard":
                post("notice", "Command too long. Please try a shorter sentence.")
                continue
            text = decode(model, np.concatenate(audio))
            if not stop.is_set() and not overflow.is_set() and text:
                post(kind, text)
