"""TinyASR speech module tests with a fake pytinyasr engine."""

import sys
import types
import unittest
from unittest import mock

import tinyasr_stt


class FakeResult:
    def __init__(self, text):
        self.text = text


class FakeModel:
    loaded = []

    def __init__(self, code):
        self.code = code
        self.calls = []

    @classmethod
    def from_pretrained(cls, code, threads=4):
        cls.loaded.append(code)
        return cls(code)

    def transcribe(self, samples, code):
        self.calls.append((len(samples), code))
        return FakeResult("  notepad kholo  ")


def fake_engine(model_cls=FakeModel):
    module = types.ModuleType("pytinyasr")
    module.Model = model_cls
    return module


class LanguageCodeTests(unittest.TestCase):
    def test_hindi_variants(self):
        for value in ("hi-IN", "hi", "Hindi", " HI-in "):
            self.assertEqual(tinyasr_stt.language_code(value), "hi")

    def test_english_variants_and_default(self):
        for value in ("en-IN", "en", "en-US", None, "", "xx-YY"):
            self.assertEqual(tinyasr_stt.language_code(value), "en")


class TranscribeTests(unittest.TestCase):
    def setUp(self):
        tinyasr_stt._models.clear()
        FakeModel.loaded = []

    def tearDown(self):
        tinyasr_stt._models.clear()

    def test_transcribes_and_strips(self):
        with mock.patch.dict(sys.modules, {"pytinyasr": fake_engine()}):
            text = tinyasr_stt.transcribe([0.0] * 16000, "hi-IN")
        self.assertEqual(text, "notepad kholo")
        self.assertEqual(FakeModel.loaded, ["hi"])

    def test_model_cached_per_language(self):
        with mock.patch.dict(sys.modules, {"pytinyasr": fake_engine()}):
            tinyasr_stt.transcribe([0.0] * 100, "hi-IN")
            tinyasr_stt.transcribe([0.0] * 100, "hi")
            tinyasr_stt.transcribe([0.0] * 100, "en-IN")
        self.assertEqual(FakeModel.loaded, ["hi", "en"])

    def test_empty_audio_is_user_error(self):
        for samples in (None, []):
            with self.assertRaises(tinyasr_stt.SpeechError):
                tinyasr_stt.transcribe(samples, "hi-IN")

    def test_ununderstood_speech_is_user_error(self):
        class SilentModel(FakeModel):
            def transcribe(self, samples, code):
                return FakeResult("   ")

        with mock.patch.dict(sys.modules, {"pytinyasr": fake_engine(SilentModel)}):
            with self.assertRaises(tinyasr_stt.SpeechError):
                tinyasr_stt.transcribe([0.0] * 100, "hi-IN")

    def test_missing_library_is_user_error(self):
        with mock.patch.dict(sys.modules, {"pytinyasr": None}):
            with self.assertRaises(tinyasr_stt.SpeechError) as ctx:
                tinyasr_stt.transcribe([0.0] * 100, "hi-IN")
        self.assertIn("pip install", str(ctx.exception))

    def test_model_load_failure_is_user_error(self):
        class BrokenModel(FakeModel):
            @classmethod
            def from_pretrained(cls, code, threads=4):
                raise OSError("network down")

        with mock.patch.dict(sys.modules, {"pytinyasr": fake_engine(BrokenModel)}):
            with self.assertRaises(tinyasr_stt.SpeechError) as ctx:
                tinyasr_stt.transcribe([0.0] * 100, "hi-IN")
        self.assertIn("internet", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
