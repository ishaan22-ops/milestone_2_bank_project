"""Chunking, extraction and prompt-template tests (no network)."""
from pathlib import Path

import pytest

from prompts import PromptRegistry
from rag import ENCODING, chunk_pages, extract_pages

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "sample-docs"


@pytest.mark.parametrize("name,pages", [
    ("savings-account-terms.pdf", 3),
    ("fees-and-charges-schedule.pdf", 3),
    ("card-dispute-procedure.pdf", 3),
    ("loan-eligibility-policy.docx", 3),
    ("privacy-policy.txt", 3),
])
def test_extract_pages_keeps_page_numbers(name, pages):
    extracted = extract_pages(name, (DOCS / name).read_bytes())
    assert [p for p, _ in extracted] == list(range(1, pages + 1))
    assert all(text.strip() for _, text in extracted)


def test_chunks_respect_size_and_overlap():
    pages = extract_pages("savings-account-terms.pdf", (DOCS / "savings-account-terms.pdf").read_bytes())
    chunks = chunk_pages(pages, size=120, overlap=20)
    assert len(chunks) > 3
    assert all(c.tokens <= 120 for c in chunks)
    first, second = ENCODING.encode(chunks[0].text), ENCODING.encode(chunks[1].text)
    tail = ENCODING.decode(first[-10:]).strip()
    assert tail and tail[:20] in chunks[1].text  # overlap carried into the next chunk
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert chunks[-1].page == 3 and all(c.pages == [c.page] for c in chunks)  # page-bounded: exact citations
    assert chunks[0].page == chunks[1].page == 1
    assert len(second) <= 120


def test_chunking_is_deterministic():
    pages = [(1, "Alpha. " * 400), (2, "Beta. " * 400)]
    a = [c.text for c in chunk_pages(pages, 300, 40)]
    b = [c.text for c in chunk_pages(pages, 300, 40)]
    assert a == b


def test_overlap_must_be_smaller_than_size():
    with pytest.raises(ValueError):
        chunk_pages([(1, "text")], 100, 100)


def test_prompt_templates_are_versioned_and_grounded():
    registry = PromptRegistry(ROOT / "prompts")
    versions = [t["version"] for t in registry.catalogue() if t["id"] == "rag_answer"]
    assert versions == [1, 2, 3]
    latest = registry.get("rag_answer")
    assert latest.version == 3 and len(latest.few_shot) >= 2
    for template in (registry.get("rag_answer", 2), latest):
        system = template.system.lower()
        for required in ("role", "scope", "refusals", "tone", "answer only from the provided context", "json"):
            assert required in system, required
    explainer = registry.get("transaction_explainer")
    assert "get_recent_transactions" in explainer.system


def test_render_fills_placeholders_and_keeps_json_braces():
    template = PromptRegistry(ROOT / "prompts").get("rag_answer", 3)
    messages = template.render(context="[S1] document: x.pdf | page: 1\nhello", question="What?")
    assert messages[0]["role"] == "system" and '{"answer": string' in messages[0]["content"]
    assert len(messages) == 1 + 2 * len(template.few_shot) + 1
    assert "What?" in messages[-1]["content"] and "{question}" not in messages[-1]["content"]


def test_unknown_version_raises():
    with pytest.raises(KeyError):
        PromptRegistry(ROOT / "prompts").get("rag_answer", 99)
