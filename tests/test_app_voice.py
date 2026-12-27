"""Tests for the voice input handler in the chat UI, with a fake transcribe()."""

import pytest

import app
from billing import config
from billing.speech import Transcript


def fake_transcribe(text="", error=None, raw_text=None):
    def transcribe(path):
        return Transcript(text=text, error=error, audio_seconds=2.7, seconds=1.1,
                          confidence=0.81 if not error else None,
                          raw_text=raw_text if raw_text is not None else text)
    return transcribe


@pytest.fixture
def recording(tmp_path):
    path = tmp_path / "recording.wav"
    path.write_bytes(b"audio")
    return path


def test_transcript_goes_into_the_textbox_and_the_file_is_deleted(monkeypatch, recording):
    monkeypatch.setattr(app.speech, "transcribe", fake_transcribe("Why was my June bill higher?"))
    text, recorder, debug = app.on_recording(str(recording), "", "C001")
    assert text == "Why was my June bill higher?"
    assert recorder is None            # the recorder is cleared
    assert not recording.exists()      # recordings are personal data
    assert "1.1 s for 2.7 s of audio" in debug and "confidence 0.81" in debug


def test_transcript_is_appended_to_text_already_typed(monkeypatch, recording):
    monkeypatch.setattr(app.speech, "transcribe", fake_transcribe("for June?"))
    text, _, _ = app.on_recording(str(recording), "Why was my bill higher ", "C001")
    assert text == "Why was my bill higher for June?"


def test_error_keeps_the_typed_text_and_still_deletes_the_file(monkeypatch, recording):
    monkeypatch.setattr(app.speech, "transcribe",
                        fake_transcribe(error="I didn't catch any speech. Please try again."))
    text, recorder, debug = app.on_recording(str(recording), "half a question", "C001")
    assert text == "half a question" and recorder is None
    assert not recording.exists()
    assert "didn't catch any speech" in debug


def test_file_is_deleted_even_if_transcription_crashes(monkeypatch, recording):
    def crash(path):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(app.speech, "transcribe", crash)
    with pytest.raises(RuntimeError):
        app.on_recording(str(recording), "", "C001")
    assert not recording.exists()


def test_debug_panel_shows_what_whisper_heard_when_ids_were_normalized(monkeypatch, recording):
    monkeypatch.setattr(app.speech, "transcribe",
                        fake_transcribe("Dispute invoice INV-1005", raw_text="Dispute invoice 10.05"))
    _, _, debug = app.on_recording(str(recording), "", "C001")
    assert 'heard: "Dispute invoice 10.05"' in debug


@pytest.mark.parametrize("value, enabled", [("on", True), ("OFF", False), (" off ", False)])
def test_voice_input_setting(monkeypatch, value, enabled):
    monkeypatch.setenv("VOICE_INPUT", value)
    assert config.voice_input_enabled() is enabled


def test_invalid_voice_input_setting_is_rejected(monkeypatch):
    monkeypatch.setenv("VOICE_INPUT", "maybe")
    with pytest.raises(ValueError):
        config.voice_input_enabled()


def test_recorder_appears_only_when_voice_input_is_on(monkeypatch):
    for value, expected in (("on", True), ("off", False)):
        monkeypatch.setenv("VOICE_INPUT", value)
        components = app.build_app().blocks.values()
        assert any(type(c).__name__ == "Audio" for c in components) is expected


def test_unknown_invoice_id_shows_a_check_in_the_debug_panel(monkeypatch, recording):
    monkeypatch.setattr(app.speech, "transcribe", fake_transcribe("Show me invoice INV-1016"))
    text, _, debug = app.on_recording(str(recording), "", "C001")
    assert text == "Show me invoice INV-1016"   # kept, for the customer to fix
    assert "**check:**" in debug and "Did you mean INV-1006?" in debug


def test_own_invoice_ids_come_from_the_logged_in_customer():
    assert app.own_invoice_ids("C001") == [f"INV-{n}" for n in range(1006, 1000, -1)]
