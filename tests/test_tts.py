"""Tests for the ElevenLabs clip generation and the reply notice, without network calls."""

import json

import httpx
import pytest

import app
from billing import config, tts


def mock_http(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setattr(config, "ELEVENLABS_API_KEY", "test-key")


def test_request_matches_the_elevenlabs_api(api_key):
    seen = {}

    def handler(request):
        seen["request"] = request
        return httpx.Response(200, content=b"ID3 fake mp3")

    audio = tts.synthesize("There's a reply waiting for you.", mock_http(handler))
    request = seen["request"]
    assert audio == b"ID3 fake mp3"
    assert request.url.path == f"/v1/text-to-speech/{config.ELEVENLABS_VOICE_ID}"
    assert request.url.params["output_format"] == "mp3_44100_64"
    assert request.headers["xi-api-key"] == "test-key"
    body = json.loads(request.content)
    assert body == {"text": "There's a reply waiting for you.", "model_id": "eleven_flash_v2_5",
                    "apply_text_normalization": "on"}


def test_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(config, "ELEVENLABS_API_KEY", None)
    with pytest.raises(tts.TTSError, match="ELEVENLABS_API_KEY"):
        tts.synthesize("hi", mock_http(lambda r: httpx.Response(200, content=b"x")))


def test_api_error_shows_status_and_reason_but_not_the_key(api_key):
    http = mock_http(lambda r: httpx.Response(401, json={"detail": "invalid_api_key"}))
    with pytest.raises(tts.TTSError) as error:
        tts.synthesize("hi", http)
    assert "401" in str(error.value) and "invalid_api_key" in str(error.value)
    assert "test-key" not in str(error.value)


def test_network_failure_is_a_clear_error(api_key):
    def handler(request):
        raise httpx.ConnectError("down", request=request)
    with pytest.raises(tts.TTSError, match="Could not reach ElevenLabs"):
        tts.synthesize("hi", mock_http(handler))


def test_generate_notice_saves_the_clip(api_key, tmp_path):
    path = tts.generate_notice(tmp_path / "voice" / "notice.mp3",
                               mock_http(lambda r: httpx.Response(200, content=b"mp3")))
    assert path.read_bytes() == b"mp3"


def test_notice_script_embeds_the_clip_when_it_exists(monkeypatch, tmp_path):
    clip = tmp_path / "notice.mp3"
    clip.write_bytes(b"mp3")
    monkeypatch.setattr(config, "NOTICE_PATH", clip)
    script = app.notice_js()
    assert '"data:audio/mpeg;base64,bXAz"' in script     # base64 of b"mp3"
    assert "document.hidden || !document.hasFocus()" in script  # another tab or another app


def test_notice_script_falls_back_to_the_browser_voice(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "NOTICE_PATH", tmp_path / "missing.mp3")
    script = app.notice_js()
    assert "const clip = null;" in script and "speechSynthesis" in script
    assert json.dumps(config.NOTICE_TEXT) in script


def test_notice_option_appears_only_when_enabled(monkeypatch):
    for value, expected in (("on", True), ("off", False)):
        monkeypatch.setenv("REPLY_NOTICE", value)
        labels = [getattr(c, "label", "") for c in app.build_app().blocks.values()]
        assert any("another tab" in (label or "") for label in labels) is expected
