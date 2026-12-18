"""All runtime settings in one place, so swapping providers is a .env change.

Groq, OpenRouter and a local llama-server all speak the OpenAI API, so only
LLM_BASE_URL, LLM_API_KEY and LLM_MODEL need to change.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY")
LLM_MODEL = os.getenv("LLM_MODEL", "llama-3.3-70b-versatile")

DB_PATH = Path(os.getenv("BILLING_DB", ROOT / "data" / "billing.db"))
POLICY_PATH = ROOT / "data" / "pricing_policy.md"

MAX_TOOL_ROUNDS = 5  # stop runaway tool loops


def make_client():
    from openai import OpenAI

    if not LLM_API_KEY:
        raise RuntimeError("Set LLM_API_KEY in .env (copy .env.example).")
    return OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY)
