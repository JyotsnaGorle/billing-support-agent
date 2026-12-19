"""Step 0: prove the key, base URL and model work before building anything."""

from billing.config import LLM_BASE_URL, LLM_MODEL, make_client

client = make_client()
resp = client.chat.completions.create(
    model=LLM_MODEL,
    messages=[{"role": "user", "content": "Say hello in five words."}],
)
print(f"{LLM_MODEL} @ {LLM_BASE_URL}")
print(resp.choices[0].message.content)
