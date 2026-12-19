"""Tests for billing/rag.py (D43). Chunking tests need no model and run fast."""

from billing.rag import load_policy_chunks, split_policy

PREAMBLE = "All prices are in EUR and exclude VAT."


def test_one_chunk_per_rule_plus_plan_table():
    sections = [c.section for c in load_policy_chunks()]
    assert sections == [
        "§1", "§1.1", "§1.2",
        "§2.1", "§2.2", "§2.3",
        "§3.1", "§3.2",
        "§4.1", "§4.2", "§4.3",
        "§5.1", "§5.2", "§5.3", "§5.4",
    ]


def test_tables_stay_whole():
    chunks = {c.section: c.text for c in load_policy_chunks()}
    for plan in ("Starter  | €29.00", "Pro      | €99.00", "Business | €299.00"):
        assert plan in chunks["§1"]
    for price in ("€0.020", "€0.010", "€0.005"):
        assert price in chunks["§2.1"]


def test_every_chunk_has_heading_and_preamble():
    for chunk in load_policy_chunks():
        section_no = chunk.section.lstrip("§").split(".")[0]
        assert chunk.embed_text.startswith(f"§{section_no} ")
        assert chunk.text == f"{chunk.embed_text}\n{PREAMBLE}"  # shown with the preamble
        assert PREAMBLE not in chunk.embed_text                  # but not embedded with it


def test_rule_text_continues_over_several_lines():
    # §2.2 spans three lines in the file, including the worked example.
    text = {c.section: c.text for c in load_policy_chunks()}["§2.2"]
    assert text.startswith("§2 Overage › 2.2 The overage charge")
    assert "billed as €0.74" in text
    assert "2.3" not in text  # stops where the next rule starts


def test_new_section_is_picked_up_without_code_changes():
    # Simulates adding a §6 (for example rate limits) to the policy.
    policy = "# Title\n\nIntro line.\n\n## 6. Rate limits\n\n6.1 Starter allows 10 calls per second.\n"
    chunks = split_policy(policy)
    assert [c.section for c in chunks] == ["§6.1"]
    assert chunks[0].embed_text == "§6 Rate limits › 6.1 Starter allows 10 calls per second."
    assert chunks[0].text == "§6 Rate limits › 6.1 Starter allows 10 calls per second.\nIntro line."
