"""Step 4 end to end: real retrieval on the sample index + qwen3:8b on Ollama + citation checks."""

import re

import pytest

from app.generation.answer import Answerer
from app.generation.llm import get_llm
from tests.integration.test_retrieval_live import HR_MANAGER, OFF_TOPIC, STAFF, make_retriever

pytestmark = pytest.mark.integration

ANSWERABLE = [
    ("How long is parental leave at full pay for the primary carer?", "hr_leave_policy.pdf",
     "16 weeks"),
    ("What is the maximum hotel cost per night in London?", "travel_expenses_policy.docx", "£180"),
    ("What is the minimum password length?", "it_security_training.pptx", "14"),
    ("Who must approve a £25,000 purchase, and how many quotes are needed?",
     "procurement_policy.pdf", "Finance Director"),
]  # fmt: skip


async def answerer(s) -> Answerer:
    return Answerer(await make_retriever(s), get_llm(), s)


def markers(text: str) -> set[str]:
    return set(re.findall(r"\[(S\d+)\]", text))


@pytest.mark.parametrize("question, source, fact", ANSWERABLE)
async def test_answer_has_valid_citations(live_settings, question, source, fact):
    a = await answerer(live_settings)
    tokens, final = [], None
    async for e in a.stream(question, HR_MANAGER):
        if e["type"] == "token":
            tokens.append(e["text"])
        elif e["type"] == "done":
            final = e["answer"]
    assert not final["refused"], final
    assert len(tokens) > 3 and "".join(tokens) == final["answer"]  # streamed word by word
    assert fact in final["answer"]
    cited = markers(final["answer"])
    assert cited and cited == {s["id"] for s in final["sources"]}  # every marker is listed
    assert source in {s["source"] for s in final["sources"]}
    for s in final["sources"]:
        assert s["url"] == f"/api/v1/documents/{s['doc_id']}/file" and s["snippet"]
        assert s["text"] and s["snippet"].rstrip(" …") in " ".join(s["text"].split())


@pytest.mark.parametrize("question", [
    "What is the CEO's favourite colour?",
    "How much bonus was paid to the sales team in 2025?",
])  # fmt: skip
async def test_unanswerable_questions_get_the_polite_refusal(live_settings, question):
    a = await answerer(live_settings)
    r = await a.answer(question, HR_MANAGER)
    assert r.refused and r.answer == a.refusal and not r.sources
    assert "company documents" in r.answer


async def test_staff_member_gets_no_salary_answer(live_settings):
    a = await answerer(live_settings)
    r = await a.answer("What is the salary range for grade G4 Software Engineer II?", STAFF)
    assert r.refused and "52" not in r.answer


@pytest.mark.parametrize("question", OFF_TOPIC)
async def test_off_topic_questions_are_refused(live_settings, question):
    # Step 9: with the low cut-off some reach the model; the answer must still be the refusal.
    a = await answerer(live_settings)
    r = await a.answer(question, HR_MANAGER)
    assert r.refused and r.answer == a.refusal and not r.sources
