"""Tests for speech-to-text, with a fake Whisper model (no download, no audio)."""

import math
from types import SimpleNamespace

from billing import speech
import pytest

from billing.speech import MAX_AUDIO_SECONDS, normalize_invoice_ids, transcribe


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


def test_very_short_recording_is_treated_as_no_speech():
    fake = FakeWhisper([segment("uh")], duration=0.3)
    result = transcribe("clip.wav", model=fake)
    assert "didn't catch any speech" in result.error and not fake.read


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


# --- Spoken invoice IDs (D59 measurement) -----------------------------------

@pytest.mark.parametrize("heard, expected", [
    ("I think invoice 10.05 has the wrong number of calls.",   # "ten oh five", all 4 runs
     "I think invoice INV-1005 has the wrong number of calls."),
    ("I want to dispute invoice INV 1006.", "I want to dispute invoice INV-1006."),
    ("Can you show me invoice 1001?", "Can you show me invoice INV-1001?"),
    ("Show me invoices 10 02 please", "Show me invoices INV-1002 please"),
    ("Invoice number 1003 is wrong", "Invoice INV-1003 is wrong"),
    ("invoice #1004", "invoice INV-1004"),
    ("What about inv1006?", "What about INV-1006?"),
    ("Dispute INV\u20111006", "Dispute INV-1006"),             # non-breaking hyphen
])
def test_spoken_invoice_ids_are_normalized(heard, expected):
    assert normalize_invoice_ids(heard) == expected


@pytest.mark.parametrize("text", [
    "My November invoice was €32.46. Why?",
    "My invoice 32.46 euros looks wrong",          # an amount, not an ID
    "Why was my June bill higher than usual?",
    "I made 1006 calls on my invoice",             # a number not after "invoice"
    "I want to dispute invoice INV-1006, the overage looks wrong.",
])
def test_other_text_is_left_alone(text):
    assert normalize_invoice_ids(text) == text


def test_normalizing_twice_changes_nothing():
    once = normalize_invoice_ids("invoice 10.05 and INV 1006")
    assert normalize_invoice_ids(once) == once


def test_transcript_keeps_what_whisper_wrote():
    result = transcribe("clip.wav", model=FakeWhisper([segment("Dispute invoice 10.05")]))
    assert result.text == "Dispute invoice INV-1005"
    assert result.raw_text == "Dispute invoice 10.05"


# --- Doubts about invoice IDs (D60) -------------------------------------------

from billing.speech import NUMBER_CONFIDENCE_THRESHOLD, Transcript, invoice_id_notices

ALICE_IDS = [f"INV-{n}" for n in range(1001, 1007)]


def heard(text, number_confidence=0.8):
    return Transcript(text=text, error=None, audio_seconds=3.0, seconds=1.0,
                      number_confidence=number_confidence)


def test_own_invoice_heard_clearly_gives_no_notice():
    assert invoice_id_notices(heard("Dispute invoice INV-1006"), ALICE_IDS) == []


def test_unknown_id_one_digit_off_suggests_the_close_one():
    [notice] = invoice_id_notices(heard("Show me INV-1016"), ALICE_IDS)
    assert "INV-1016" in notice and "Did you mean INV-1006?" in notice


def test_unknown_id_with_several_close_ones_suggests_none():
    # INV-1000 is one digit away from INV-1001..1006 alike
    [notice] = invoice_id_notices(heard("Show me INV-1000"), ALICE_IDS)
    assert "Did you mean" not in notice and "Please check the number" in notice


def test_another_customers_id_is_just_not_on_your_account():
    # Bob's INV-1007 is not revealed as existing: same message as a made-up ID
    [notice] = invoice_id_notices(heard("Show me INV-1007"), ALICE_IDS)
    assert notice.startswith("I heard INV-1007, but there's no invoice with that number")


def test_unsure_number_asks_to_check_or_repeat():
    low = NUMBER_CONFIDENCE_THRESHOLD - 0.1
    [notice] = invoice_id_notices(heard("Dispute INV-1006", number_confidence=low), ALICE_IDS)
    assert "not sure I heard the invoice number" in notice


def test_no_invoice_id_no_notice_even_if_unsure():
    assert invoice_id_notices(heard("I made 147 calls", number_confidence=0.1), ALICE_IDS) == []


def test_number_confidence_is_the_lowest_digit_word():
    words = [SimpleNamespace(word=" invoice", probability=0.2),   # not a number: ignored
             SimpleNamespace(word=" 10", probability=0.86),
             SimpleNamespace(word=".05", probability=0.74)]
    seg = segment("invoice 10.05")
    seg.words = words
    result = transcribe("clip.wav", model=FakeWhisper([seg]))
    assert result.number_confidence == 0.74


def test_word_probabilities_are_requested():
    fake = FakeWhisper([segment("Hello")])
    transcribe("clip.wav", model=fake)
    assert fake.kwargs["word_timestamps"] is True
