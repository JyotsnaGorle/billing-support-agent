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
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from billing import config

log = logging.getLogger(__name__)

MAX_AUDIO_SECONDS = 30  # longer recordings are refused, so one can't tie up the CPU
MIN_AUDIO_SECONDS = 0.5  # shorter ones are an accidental click, not a question
# Below this word probability for a number, ask the customer to check the invoice
# ID (D60). Measured on clean synthetic speech: correctly heard numbers scored
# 0.43-0.89, so 0.4 gives no false alarms there but little margin. To revisit
# with real voices.
NUMBER_CONFIDENCE_THRESHOLD = 0.4

# A hint text for Whisper with our billing terms, so it writes "INV-1006" and
# "overage" rather than guesses that sound alike. Whisper treats it as text that
# came before the recording.
INITIAL_PROMPT = (
    "Acme Cloud API billing support. Questions about invoices such as INV-1001 and "
    "INV-1006, the monthly plan fee, API overage, extra calls, refunds and disputes "
    "on the Starter, Pro and Business plans. Amounts in euros, for example €31.94."
)


# Spoken invoice IDs, as Whisper writes them (D59 measurement):
#   "invoice ten oh five" -> "invoice 10.05"     "INV 1006" -> no hyphen
# Our IDs are "INV-" plus 4 digits. Two rules, nothing else is touched:
# 1. "invoice"/"invoices", optionally "number"/"no."/"#", then 4 digits that may
#    be split by ".", "," or a space, and not followed by a currency, so an
#    amount ("invoice 32.46 euros") stays as it is.
INVOICE_WORD_ID = re.compile(
    r"\b(invoices?)\s+(?:number\s+|no\.?\s*|#\s*)?(\d{2})[.,\s]?(\d{2})\b"
    r"(?!\s*(?:euros?\b|eur\b|€))",
    re.IGNORECASE,
)
# 2. "INV" followed by 4 digits, with a space, "#" or any kind of dash.
INV_PREFIX_ID = re.compile(r"\bINV\s*[-#\u2010-\u2015]?\s*(\d{4})\b", re.IGNORECASE)


def normalize_invoice_ids(text: str) -> str:
    """Rewrite spoken invoice IDs to the form the tools use: "INV-1005"."""
    text = INVOICE_WORD_ID.sub(lambda m: f"{m.group(1)} INV-{m.group(2)}{m.group(3)}", text)
    return INV_PREFIX_ID.sub(lambda m: f"INV-{m.group(1)}", text)


@dataclass(frozen=True)
class Transcript:
    text: str                 # empty when error is set; invoice IDs normalized
    error: str | None         # a message for the customer, or None
    audio_seconds: float      # length of the recording
    seconds: float            # time spent transcribing
    language: str | None = None
    confidence: float | None = None  # 0-1, from Whisper's average log-probability
    raw_text: str = ""        # what Whisper wrote, before normalize_invoice_ids()
    number_confidence: float | None = None  # lowest probability of a word with digits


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
            word_timestamps=True,  # gives a probability per word, for numbers (D60)
        )
        if info.duration < MIN_AUDIO_SECONDS:
            return failed("I didn't catch any speech. Please try again.", info.duration)
        if info.duration > MAX_AUDIO_SECONDS:
            return failed(f"The recording is too long. Please keep it under "
                          f"{MAX_AUDIO_SECONDS} seconds.", info.duration)
        segments = list(segments)
    except Exception as exc:  # unreadable or unsupported audio, a broken model file
        log.warning("Transcription failed: %r", exc)
        return failed("Sorry, I couldn't process that recording. Please try again or type.")

    raw_text = " ".join(s.text.strip() for s in segments).strip()
    if not raw_text:
        return failed("I didn't catch any speech. Please try again.", info.duration)
    return Transcript(
        text=normalize_invoice_ids(raw_text),
        raw_text=raw_text,
        error=None,
        audio_seconds=info.duration,
        seconds=time.perf_counter() - start,
        language=info.language,
        confidence=_confidence(segments),
        number_confidence=_number_confidence(segments),
    )


def _number_confidence(segments) -> float | None:
    """The lowest probability among words that contain a digit, such as "10",
    ".05" or "-1006,". None if the recording had no numbers."""
    probs = [w.probability for s in segments for w in (getattr(s, "words", None) or [])
             if any(ch.isdigit() for ch in w.word)]
    return min(probs) if probs else None


INVOICE_ID = re.compile(r"\bINV-(\d{4})\b")


def invoice_id_notices(transcript: Transcript, own_invoice_ids: list[str]) -> list[str]:
    """Doubts about the invoice IDs in a transcript, as messages for the customer (D60).

    Two checks, before anything is sent to the agent:
    - an ID that isn't one of the customer's own invoices. If exactly one of
      theirs differs by one digit, it is suggested. Only the customer's own IDs
      are used, so this reveals nothing about other customers.
    - Whisper was unsure about a number (NUMBER_CONFIDENCE_THRESHOLD).
    """
    heard = INVOICE_ID.findall(transcript.text)
    if not heard:
        return []
    own = {i.removeprefix("INV-") for i in own_invoice_ids}
    notices = []
    for digits in dict.fromkeys(heard):  # each ID once, in order
        if digits in own:
            continue
        close = [o for o in sorted(own)
                 if sum(a != b for a, b in zip(o, digits)) == 1]
        message = f"I heard INV-{digits}, but there's no invoice with that number on your account."
        message += f" Did you mean INV-{close[0]}?" if len(close) == 1 else " Please check the number."
        notices.append(message)
    unsure = (transcript.number_confidence is not None
              and transcript.number_confidence < NUMBER_CONFIDENCE_THRESHOLD)
    if unsure and not notices:
        notices.append("I'm not sure I heard the invoice number right. "
                       "Please check it, or say it again.")
    return notices
