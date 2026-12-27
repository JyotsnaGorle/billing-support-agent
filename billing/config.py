"""All runtime settings in one place, so swapping providers is a .env change.

Groq, OpenRouter and a local llama-server all speak the OpenAI API, so only
LLM_BASE_URL, LLM_API_KEY and LLM_MODEL need to change.
"""

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
# The eval judge: a different model family from the agent, so it is less inclined
# to approve its own style of answer (D52, D53).
JUDGE_MODEL = os.getenv("JUDGE_MODEL", "qwen/qwen3.8-27b")

POLICY_PATH = ROOT / "data" / "pricing_policy.md"
POLICY_MODES = ("rag", "full")


def policy_mode() -> str:
    """How the agent gets the policy (D42): 'rag' searches it with the
    search_policy tool, 'full' puts the whole file in the system prompt."""
    mode = os.getenv("POLICY_MODE", "rag")
    if mode not in POLICY_MODES:
        raise ValueError(f"POLICY_MODE must be one of {POLICY_MODES}, not {mode!r}.")
    return mode


# Local embedding model for policy search (D38). The revision pins the exact
# files on Hugging Face, so scores and eval results stay comparable over time.
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
EMBEDDING_REVISION = os.getenv("EMBEDDING_REVISION", "1110a243fdf4706b3f48f1d95db1a4f5529b4d41")

# Local speech-to-text with faster-whisper (D59). The revision is pinned for the
# default model only; if you choose another size, set WHISPER_REVISION yourself
# or leave it empty for the latest files.
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
WHISPER_REVISION = os.getenv(
    "WHISPER_REVISION",
    "536b0662742c02347bc0e980a01041f333bce120" if WHISPER_MODEL == "small" else "",
) or None
WHISPER_LANGUAGE = os.getenv("WHISPER_LANGUAGE", "en") or None  # empty: detect the language


# "There's a reply waiting" notice when the chat tab is hidden (D61). The clip
# is generated once with ElevenLabs (python -m billing.tts); without it the
# browser's own voice says the same sentence.
NOTICE_TEXT = "There's a reply waiting for you."
NOTICE_PATH = ROOT / "data" / "voice" / "reply-waiting.mp3"
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY")
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")  # "George"
ELEVENLABS_MODEL = os.getenv("ELEVENLABS_MODEL", "eleven_flash_v2_5")


def reply_notice_enabled() -> bool:
    """REPLY_NOTICE=on (default) shows the "tell me when a reply is ready" option."""
    value = os.getenv("REPLY_NOTICE", "on").strip().lower()
    if value not in ("on", "off"):
        raise ValueError(f"REPLY_NOTICE must be 'on' or 'off', not {value!r}")
    return value == "on"


def voice_input_enabled() -> bool:
    """VOICE_INPUT=on (default) shows the microphone and loads Whisper; off hides both."""
    value = os.getenv("VOICE_INPUT", "on").strip().lower()
    if value not in ("on", "off"):
        raise ValueError(f"VOICE_INPUT must be 'on' or 'off', not {value!r}")
    return value == "on"


# These two are functions, not constants, so tests can change them with
# environment variables after this module has been imported.

def db_path() -> Path:
    """The billing database. Override with BILLING_DB (tests use a temp copy)."""
    return Path(os.getenv("BILLING_DB", ROOT / "data" / "billing.db"))


def today() -> date:
    """Today's date for policy checks. Override with BILLING_TODAY=YYYY-MM-DD
    so tests and evals give the same result whatever the real date is."""
    fixed = os.getenv("BILLING_TODAY")
    return date.fromisoformat(fixed) if fixed else date.today()


def make_client(**options):
    """The model client. `options` go to the OpenAI client, for example
    max_retries or http_client (the evals use both, D53)."""
    from openai import OpenAI

    if not LLM_API_KEY:
        raise RuntimeError("Set LLM_API_KEY in .env (copy .env.example).")
    return OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, **options)
