"""Text-to-speech with ElevenLabs, used once to make the "reply waiting" clip (D61).

    python -m billing.tts     # writes data/voice/reply-waiting.mp3

The clip is a fixed sentence, so ElevenLabs is called only when the file is
made, never while customers chat: no customer data goes to ElevenLabs, and the
free tier's monthly credits are barely touched (about 32 characters, at 0.5
credits per character on Flash). The chat plays the saved file.

Plain HTTP with httpx (already a dependency) instead of the ElevenLabs SDK: it
is one POST, and the SDK's docs don't say what its convert() returns.
"""

import sys
from pathlib import Path

import httpx

from billing import config

API_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
OUTPUT_FORMAT = "mp3_44100_64"  # small files, plenty for speech
TIMEOUT_SECONDS = 15


class TTSError(Exception):
    """Speech could not be made; the message says why, without the API key."""


def synthesize(text: str, http: httpx.Client | None = None) -> bytes:
    """MP3 audio for `text`. Raises TTSError with a readable reason."""
    if not config.ELEVENLABS_API_KEY:
        raise TTSError("Set ELEVENLABS_API_KEY in .env first.")
    http = http or httpx.Client(timeout=TIMEOUT_SECONDS)
    try:
        response = http.post(
            API_URL.format(voice_id=config.ELEVENLABS_VOICE_ID),
            params={"output_format": OUTPUT_FORMAT},
            headers={"xi-api-key": config.ELEVENLABS_API_KEY},
            json={
                "text": text,
                "model_id": config.ELEVENLABS_MODEL,
                # Flash doesn't read numbers properly unless this is on.
                "apply_text_normalization": "on",
            },
        )
    except httpx.HTTPError as exc:
        raise TTSError(f"Could not reach ElevenLabs: {type(exc).__name__}") from exc
    if response.status_code != 200:
        # The body explains quota, voice or plan problems; it never contains the key.
        raise TTSError(f"ElevenLabs answered {response.status_code}: {response.text[:300]}")
    if not response.content:
        raise TTSError("ElevenLabs returned no audio.")
    return response.content


def generate_notice(path: Path | None = None, http: httpx.Client | None = None) -> Path:
    """Make the reply-waiting clip and save it."""
    path = path or config.NOTICE_PATH
    audio = synthesize(config.NOTICE_TEXT, http)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(audio)
    return path


def main() -> None:
    try:
        path = generate_notice()
    except TTSError as exc:
        sys.exit(f"Not generated: {exc}")
    print(f"Saved {path.relative_to(config.ROOT)} ({path.stat().st_size / 1024:.0f} KB): "
          f"\"{config.NOTICE_TEXT}\"")


if __name__ == "__main__":
    main()
