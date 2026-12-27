"""Tests for speech-to-text, with a fake Whisper model (no download, no audio)."""

import math
from types import SimpleNamespace

from billing import speech
from billing.speech import MAX_AUDIO_SECONDS, transcribe


def segment(text, start=0.0, end=2.0, prob=0.9):
    return SimpleNamespace(text=text, start=start, end=end, avg_logprob=math.log(prob))


class FakeWhisper:
    """Mimics WhisperModel.transcribe(): (lazy segments, info). Records the call
    and whether the segments were read, which is when real transcription runs."""

    def __init__(self, segments=(), duration=4.0, error=None):
        self.segments = list(segments)
        self.duration = duration
        self.error = error
        self.kwargs = None
        self.read = False

    def transcribe(self, audio, **kwargs):
        if self.error:
            raise self.error
        self.kwargs = kwargs

        def lazy():
            self.read = True
            yield from self.segments

        return lazy(), SimpleNamespace(duration=self.duration, language="en")


def test_segments_are_joined_into_one_text():
    fake = FakeWhisper([segment(" Why was my June bill "), segment(" higher? ", 2.0, 3.0)])
    result = transcribe("clip.wav", model=fake)
    assert result.text == "Why was my June bill higher?"
    assert result.error is None and result.language == "en" and result.audio_seconds == 4.0


def test_settings_passed_to_whisper():
    fake = FakeWhisper([segment("Hello")])
    transcribe("clip.wav", model=fake)
    assert fake.kwargs["language"] == "en"                # WHISPER_LANGUAGE default
    assert fake.kwargs["vad_filter"] is True              # skip silence
    assert "INV-1006" in fake.kwargs["initial_prompt"]    # billing vocabulary


def test_too_long_recording_is_refused_before_transcribing():
    fake = FakeWhisper([segment("...")], duration=MAX_AUDIO_SECONDS + 5)
    result = transcribe("clip.wav", model=fake)
    assert result.text == "" and "too long" in result.error
    assert not fake.read  # the expensive part never ran


def test_silence_gives_a_friendly_error():
    result = transcribe("clip.wav", model=FakeWhisper([]))
    assert result.text == "" and "didn't catch any speech" in result.error


def test_unreadable_audio_gives_a_friendly_error():
    result = transcribe("clip.wav", model=FakeWhisper(error=RuntimeError("Invalid data")))
    assert result.text == "" and "couldn't process" in result.error
    assert "Invalid data" not in result.error  # internal details stay in the log


def test_confidence_is_weighted_by_segment_length():
    fake = FakeWhisper([segment("a", 0, 3, prob=0.9), segment("b", 3, 4, prob=0.5)])
    result = transcribe("clip.wav", model=fake)
    assert math.isclose(result.confidence, (0.9 * 3 + 0.5 * 1) / 4)


def test_model_is_loaded_once(monkeypatch):
    loads = []

    class CountingModel:
        def __init__(self, *args, **kwargs):
            loads.append(kwargs)

    import faster_whisper
    monkeypatch.setattr(faster_whisper, "WhisperModel", CountingModel)
    monkeypatch.setattr(speech, "_model", None)
    assert speech.get_model() is speech.get_model()
    assert len(loads) == 1 and loads[0]["compute_type"] == "int8" and loads[0]["device"] == "cpu"
