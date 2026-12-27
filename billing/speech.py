"""Local speech-to-text with faster-whisper (D59).

The customer records a question; transcribe() turns the audio into text on this
machine, so recordings never go to a third party. The agent then gets the text
like a typed message: the agent and its tools don't change.

The Whisper model is loaded once, on first use (same pattern as the policy
index, D39). It runs on the CPU with 8-bit weights ("int8"): CTranslate2 has no
GPU support on macOS, and int8 is the fastest CPU option.
"""

import logging
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from billing import config

log = logging.getLogger(__name__)

MAX_AUDIO_SECONDS = 30  # longer recordings are refused, so one can't tie up the CPU

# A hint text for Whisper with our billing terms, so it writes "INV-1006" and
# "overage" rather than guesses that sound alike. Whisper treats it as text that
# came before the recording.
INITIAL_PROMPT = (
    "Acme Cloud API billing support. Questions about invoices such as INV-1001 and "
    "INV-1006, the monthly plan fee, API overage, extra calls, refunds and disputes "
    "on the Starter, Pro and Business plans. Amounts in euros, for example €31.94."
)


@dataclass(frozen=True)
class Transcript:
    text: str                 # empty when error is set
    error: str | None         # a message for the customer, or None
    audio_seconds: float      # length of the recording
    seconds: float            # time spent transcribing
    language: str | None = None
    confidence: float | None = None  # 0-1, from Whisper's average log-probability


_model = None
_model_lock = threading.Lock()


def get_model():
    """Load the Whisper model on first use, then reuse it."""
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel  # slow import

            _model = WhisperModel(
                config.WHISPER_MODEL, device="cpu", compute_type="int8",
                revision=config.WHISPER_REVISION,
            )
    return _model


def _confidence(segments) -> float | None:
    """Mean per-token probability, weighted by each segment's length.

    Whisper reports avg_logprob per segment; exp() turns it into a probability.
    It's a rough signal: low values mean the model was unsure, high values
    don't guarantee the words are right.
    """
    weighted = [(math.exp(s.avg_logprob), max(s.end - s.start, 0.01)) for s in segments]
    if not weighted:
        return None
    return sum(p * w for p, w in weighted) / sum(w for _, w in weighted)


def transcribe(path: str | Path, model=None) -> Transcript:
    """Turn a recording into text. Never raises: problems come back as `error`."""
    start = time.perf_counter()
    model = model or get_model()

    def failed(message: str, audio_seconds: float = 0.0) -> Transcript:
        return Transcript("", message, audio_seconds, time.perf_counter() - start)

    try:
        # Returns quickly: the audio is decoded and checked here, but the actual
        # transcription only runs while we read the segments below.
        segments, info = model.transcribe(
            str(path),
            language=config.WHISPER_LANGUAGE,
            initial_prompt=INITIAL_PROMPT,
            vad_filter=True,     # skip silence, where Whisper tends to invent text
            beam_size=5,
        )
        if info.duration > MAX_AUDIO_SECONDS:
            return failed(f"The recording is too long. Please keep it under "
                          f"{MAX_AUDIO_SECONDS} seconds.", info.duration)
        segments = list(segments)
    except Exception as exc:  # unreadable or unsupported audio, a broken model file
        log.warning("Transcription failed: %r", exc)
        return failed("Sorry, I couldn't process that recording. Please try again or type.")

    text = " ".join(s.text.strip() for s in segments).strip()
    if not text:
        return failed("I didn't catch any speech. Please try again.", info.duration)
    return Transcript(
        text=text,
        error=None,
        audio_seconds=info.duration,
        seconds=time.perf_counter() - start,
        language=info.language,
        confidence=_confidence(segments),
    )
