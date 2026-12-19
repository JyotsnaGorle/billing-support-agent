"""Retrieval over the pricing policy (docs/DECISIONS.md, D36-D43).

Step 1: chunking. The policy is split into one chunk per numbered rule (§2.2),
plus a chunk for any text before a section's first rule, such as the §1 plan
table. Each chunk carries its section heading, so it makes sense on its own.

The policy's preamble line ("All prices are in EUR and exclude VAT.") is added
to the text shown to the model, but not to the text that is embedded: shared
by every chunk, it would make them all look more alike to the search.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from billing import config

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
