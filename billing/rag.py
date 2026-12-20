"""Retrieval over the pricing policy (docs/DECISIONS.md, D36-D43).

Chunking: the policy is split into one chunk per numbered rule (§2.2),
plus a chunk for any text before a section's first rule, such as the §1 plan
table. Each chunk carries its section heading, so it makes sense on its own.

The policy's preamble line ("All prices are in EUR and exclude VAT.") is added
to the text shown to the model, but not to the text that is embedded: shared
by every chunk, it would make them all look more alike to the search.

Search: each chunk's embed_text is turned into a vector by a local embedding
model, kept in memory (D39). A query is embedded the same way and compared
with every chunk; the k most similar chunks are returned with their scores.
"""

import re
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from billing import config

TOP_K = 3  # chunks returned per search (D37)

SECTION_RE = re.compile(r"^## (\d+)\. (.+)$")  # "## 2. Overage"
RULE_RE = re.compile(r"^(\d+\.\d+) ")          # "2.2 The overage charge ..."


@dataclass
class Chunk:
    section: str     # "§2.2", or "§1" for text before a section's first rule
    embed_text: str  # what the search compares: heading and rule, no preamble
    text: str        # what the model is shown: embed_text plus the preamble


def split_policy(markdown: str) -> list[Chunk]:
    """Split the policy into chunks, one per numbered rule (D36).

    Walks the file line by line. A "## N. Title" line starts a new section,
    a "N.M " line starts a new rule; every other line belongs to whatever
    chunk is open. Lines before the first section are the preamble.
    """
    preamble: list[str] = []
    chunks: list[Chunk] = []
    heading = None        # "§2 Overage", the current section's heading
    chunk_id = None       # "§2.2", or "§2" before the section's first rule
    lines: list[str] = [] # lines of the chunk being collected

    def finish_chunk() -> None:
        body = "\n".join(lines).strip()
        if not body:
            return  # e.g. a section heading directly followed by its first rule
        if "." in chunk_id:   # a rule: "§2 Overage › 2.2 The overage charge ..."
            embed_text = f"{heading} › {body}"
        else:                 # text before the first rule, e.g. the plan table
            embed_text = f"{heading} (overview)\n{body}"
        chunks.append(Chunk(chunk_id, embed_text, "\n".join([embed_text, *preamble])))

    for line in markdown.splitlines():
        if line.startswith("# "):  # the document title
            continue

        if section := SECTION_RE.match(line):
            if heading:
                finish_chunk()
            number, title = section.groups()
            heading, chunk_id, lines = f"§{number} {title}", f"§{number}", []
        elif heading is None:  # still before the first section
            if line.strip():
                preamble.append(line.strip())
        elif rule := RULE_RE.match(line):
            finish_chunk()
            chunk_id, lines = f"§{rule.group(1)}", [line]
        else:
            lines.append(line)

    if heading:
        finish_chunk()
    return chunks


def load_policy_chunks(path: Path | None = None) -> list[Chunk]:
    path = path or config.ROOT / "data" / "pricing_policy.md"
    return split_policy(path.read_text())


@dataclass
class SearchResult:
    chunk: Chunk
    score: float  # cosine similarity, from -1 to 1: higher is more similar


class PolicyIndex:
    """The policy's chunks and their vectors, held in memory."""

    def __init__(self, chunks: list[Chunk], model):
        self.chunks = chunks
        self.model = model
        # normalize_embeddings=True scales every vector to length 1. For such
        # vectors, cosine similarity is just the dot product.
        self.vectors = model.encode([c.embed_text for c in chunks], normalize_embeddings=True)

    def search(self, query: str, k: int = TOP_K) -> list[SearchResult]:
        query = query.strip()
        if not query:
            raise ValueError("Search query is empty.")
        query_vector = self.model.encode(query, normalize_embeddings=True)
        scores = self.vectors @ query_vector       # one score per chunk
        best = np.argsort(scores)[::-1][:k]        # indexes of the k highest scores
        return [SearchResult(self.chunks[i], float(scores[i])) for i in best]


_index: PolicyIndex | None = None
_index_lock = threading.Lock()  # Gradio handles requests in parallel threads


def get_index() -> PolicyIndex:
    """Load the model and build the index on first use, then reuse it (D39).

    Loading PyTorch and the model takes a few seconds, so it happens only when
    something actually searches, not when this module is imported.
    """
    global _index
    with _index_lock:
        if _index is None:
            from sentence_transformers import SentenceTransformer  # slow import

            model = SentenceTransformer(config.EMBEDDING_MODEL, revision=config.EMBEDDING_REVISION)
            _index = PolicyIndex(load_policy_chunks(), model)
    return _index


def search(query: str, k: int = TOP_K) -> list[SearchResult]:
    return get_index().search(query, k)
