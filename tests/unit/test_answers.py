"""Step 4 answers: prompt, streaming Ollama client, Answerer (fake retrieval + fake LLM), routes."""

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.access import AccessScope
from app.core.config import Settings
from app.generation.answer import Answerer, format_passages, words_of
from app.generation.citations import Checked
from app.generation.llm import LLMError, OllamaClient
from app.generation.prompts import load_prompt
from app.retrieval.retriever import Passage, RetrievalResult
from tests.unit.retrieval_fakes import build_retriever, build_store, settings

PROMPTS = Path(__file__).parents[2] / "prompts"
HR = AccessScope.of("hr_manager", ["hr", "admin"], ["all"])
STAFF = AccessScope.of("staff_member", ["staff"], ["General", "IT"])
S = Settings(_env_file=None, prompts_dir=PROMPTS)


def passage(n, text, source="doc.pdf", heading="Heading", page=1):
    return Passage(f"p{n}", 0.9, 0.5, {
        "doc_id": f"doc-{n}", "source": source, "title": source.split(".")[0],
        "heading_text": heading, "heading_path": [source.split(".")[0], heading],
        "page": page, "text": text})  # fmt: skip


PASSAGES = [
    passage(1, "The primary carer gets 16 weeks of parental leave at full pay.",
            "hr_leave_policy.pdf", "5. Parental leave", 2),
    passage(2, "The maximum hotel cost per night in London is £180.",
            "travel_expenses_policy.docx", "3. Hotels", None),
    passage(3, "Report a stolen laptop to the IT Service Desk within 1 hour.",
            "it_security_training.pptx", "Lost or stolen device", 6),
]  # fmt: skip


class FakeRetriever:
    def __init__(self, passages):
        self.passages, self.calls = passages, []

    async def retrieve(self, question, scope, history=None):
        self.calls.append((question, scope, history))
        return RetrievalResult(question, question, False, list(self.passages), 20,
                               timings_ms={"total": 1.0})  # fmt: skip


class FakeStreamLLM:
    """Streams a fixed reply in small pieces (or fails after `fail_after` pieces)."""

    def __init__(self, reply="", piece=3, fail_after=None):
        self.reply, self.piece, self.fail_after, self.messages = reply, piece, fail_after, []

    async def stream_chat(self, messages, **kw):
        self.messages.append(messages)
        for i in range(0, len(self.reply), self.piece):
            if self.fail_after is not None and i // self.piece >= self.fail_after:
                raise LLMError("stream broke off")
            yield self.reply[i : i + self.piece]


async def run(answerer, question="q?", scope=HR):
    events = [e async for e in answerer.stream(question, scope)]
    tokens = [e["text"] for e in events if e["type"] == "token"]
    assert events[0]["type"] == "retrieval" and events[-1]["type"] == "done"
    return tokens, events[-1]["answer"]


def make(reply="", passages=PASSAGES, **kw):
    llm = FakeStreamLLM(reply, **kw)
    return Answerer(FakeRetriever(passages), llm, S), llm


# ---------- prompt ----------


def test_answer_prompt_has_version_and_texts():
    p = load_prompt("answer_v1", PROMPTS)
    assert p.name == "answer" and p.version >= 1 and p.tag == f"answer@{p.version}"
    for key in ("refusal", "not_found", "unavailable"):
        assert p.extras[key]
    assert "couldn't find this in the company documents" in p.extras["refusal"]


def test_answer_prompt_renders_numbered_passages():
    a, _ = make()
    msgs = a.messages("How long is parental leave?", PASSAGES)
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "[S1] to [S3]" in system and a.prompt.extras["not_found"] in system
    assert "[S1] Source: hr_leave_policy.pdf — 5. Parental leave (page 2)" in user
    assert "[S3] Source: it_security_training.pptx" in user
    assert "How long is parental leave?" in user and "{" not in user.split("Question:")[1]


def test_passage_text_with_braces_does_not_break_the_prompt():
    a, _ = make()
    p = passage(1, "Use {placeholder} and {0} literally.")
    assert "{placeholder}" in a.messages("q", [p])[1]["content"]


def test_format_passages_numbering():
    out = format_passages(PASSAGES)
    assert out.index("[S1]") < out.index("[S2]") < out.index("[S3]")


# ---------- streaming Ollama client ----------


def ollama_stream(pieces, status=200):
    body = "\n".join(json.dumps({"message": {"content": p}, "done": False}) for p in pieces)
    body += "\n" + json.dumps({"message": {"content": ""}, "done": True}) + "\n"
    return httpx.Response(status, text=body)


async def test_stream_chat_yields_pieces_and_skips_thinking():
    sent = {}

    def handler(request):
        sent.update(json.loads(request.content))
        return ollama_stream(["<think>", "hmm", "</think>", "Leave ", "is ", "16 weeks [S1]."])

    llm = OllamaClient(Settings(_env_file=None), transport=httpx.MockTransport(handler))
    pieces = [p async for p in llm.stream_chat([{"role": "user", "content": "q"}])]
    assert pieces == ["Leave ", "is ", "16 weeks [S1]."]
    assert sent["stream"] is True and sent["think"] is False
    assert sent["options"]["num_predict"] == Settings(_env_file=None).llm_max_tokens


async def test_stream_chat_retries_before_the_first_piece():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(500) if len(calls) == 1 else ollama_stream(["ok"])

    s = Settings(_env_file=None, llm_retries=1)
    llm = OllamaClient(s, transport=httpx.MockTransport(handler))
    assert [p async for p in llm.stream_chat([])] == ["ok"] and len(calls) == 2


async def test_stream_chat_gives_up_after_retries():
    s = Settings(_env_file=None, llm_retries=1)
    llm = OllamaClient(s, transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(LLMError):
        _ = [p async for p in llm.stream_chat([])]


async def test_stream_chat_error_line_raises():
    def handler(request):
        return httpx.Response(200, text=json.dumps({"error": "model not found"}) + "\n")

    s = Settings(_env_file=None, llm_retries=0)
    with pytest.raises(LLMError, match="model not found"):
        _ = [p async for p in OllamaClient(s, transport=httpx.MockTransport(handler))
             .stream_chat([])]  # fmt: skip


# ---------- Answerer ----------


async def test_good_answer_streams_word_by_word_with_sources():
    reply = ("The primary carer gets 16 weeks of parental leave at full pay [S1]. "
             "London hotels cost at most £180 per night [S2].")  # fmt: skip
    a, llm = make(reply)
    tokens, ans = await run(a, "Leave and hotels?")
    assert "".join(tokens) == ans["answer"] == reply
    assert len(tokens) == len(reply.split())  # one token per word
    assert not ans["refused"] and ans["removed"] == []
    assert [s["id"] for s in ans["sources"]] == ["S1", "S2"]  # S3 is not cited, not listed
    s1 = ans["sources"][0]
    assert s1["source"] == "hr_leave_policy.pdf" and s1["page"] == 2
    assert s1["heading_path"] == ["hr_leave_policy", "5. Parental leave"]
    assert s1["url"] == "/documents/doc-1/file" and "16 weeks" in s1["snippet"]
    assert ans["prompt"] == a.prompt.tag and ans["raw_answer"] == reply
    assert len(llm.messages) == 1


async def test_every_marker_in_the_answer_matches_a_listed_source():
    reply = "Report it within 1 hour to the IT Service Desk [S3][S9]. Hotels are £180 [S2]."
    _, ans = await run(make(reply)[0])
    import re

    markers = set(re.findall(r"\[(S\d+)\]", ans["answer"]))
    assert markers == {s["id"] for s in ans["sources"]} == {"S2", "S3"}


async def test_unsupported_sentence_is_never_streamed():
    reply = ("The primary carer gets 16 weeks of parental leave at full pay [S1]. "
             "The secondary carer gets 12 weeks at full pay [S1]. "
             "Everyone also gets a free company car.")  # fmt: skip
    tokens, ans = await run(make(reply, piece=1)[0])
    streamed = "".join(tokens)
    assert "12 weeks" not in streamed and "company car" not in streamed
    assert streamed == ans["answer"]
    assert {r["reason"] for r in ans["removed"]} >= {"no citation"}
    assert len(ans["removed"]) == 2


async def test_uncited_answer_becomes_the_refusal():
    a, _ = make("The primary carer gets 16 weeks of parental leave. Hotels are £180.")
    tokens, ans = await run(a)
    assert ans["refused"] and ans["reason"] == "no_supported_sentences"
    assert "".join(tokens) == ans["answer"] == a.refusal and ans["sources"] == []


async def test_model_not_found_reply_becomes_the_refusal():
    a, _ = make("I couldn't find this in the documents.")
    _, ans = await run(a)
    assert ans["refused"] and ans["answer"] == a.refusal


async def test_no_passages_refuses_without_calling_the_model():
    a, llm = make("should not be used", passages=[])
    tokens, ans = await run(a, "What is the CEO's favourite colour?")
    assert ans["refused"] and ans["reason"] == "no_passages"
    assert "".join(tokens) == a.refusal and "couldn't find" in a.refusal
    assert llm.messages == []


async def test_model_failure_gives_a_clear_message():
    reply = "The primary carer gets 16 weeks of parental leave at full pay [S1]. " * 3
    a, _ = make(reply, piece=5, fail_after=20)
    tokens, ans = await run(a)
    assert ans["refused"] and ans["reason"] == "llm_unavailable"
    assert a.prompt.extras["unavailable"] in "".join(tokens)
    assert "".join(tokens) == ans["answer"]


async def test_answer_collects_the_stream():
    a, _ = make("London hotels cost at most £180 per night [S2].")
    r = await a.answer("hotel?", HR)
    assert r.answer.endswith("[S2].") and r.sources[0].id == "S2" and not r.refused


async def test_numbers_from_the_question_are_allowed():
    p = passage(1, "| £10,000.01 to £50,000 | Finance Director | 3 written quotes |")
    a, _ = make("The Finance Director must approve a £25,000 purchase [S1].", passages=[p])
    _, ans = await run(a, "Who must approve a £25,000 purchase?")
    assert not ans["refused"]


def test_words_of_spacing():
    items = [Checked("A b [S1].", "fact"), Checked("C [S1].", "fact"),
             Checked("- D [S1]", "fact", new_line=True)]  # fmt: skip
    assert "".join(words_of(items, started=False)) == "A b [S1]. C [S1].\n- D [S1]"
    assert words_of([Checked("E.", "fact")], started=True) == [" E."]


def test_answerer_needs_the_refusal_texts(tmp_path):
    (tmp_path / "bad.yaml").write_text("version: 1\nsystem: s\nuser: u\n")
    with pytest.raises(ValueError, match="refusal"):
        Answerer(FakeRetriever([]), FakeStreamLLM(), S, load_prompt("bad", tmp_path))


# ---------- access groups still apply (real retriever with fakes) ----------


async def test_staff_cannot_get_salary_answer_and_model_is_not_called():
    s = settings(prompts_dir=PROMPTS)
    retriever = build_retriever(s, build_store(s))
    llm = FakeStreamLLM("Grade G4 pays £52,000 to £68,000 [S1].")
    a = Answerer(retriever, llm, s)
    _, ans = await run(a, "What is the salary range for grade G4 Software Engineer II?", STAFF)
    assert ans["refused"] and "52,000" not in ans["answer"] and llm.messages == []
    _, ans = await run(a, "What is the salary range for grade G4 Software Engineer II?", HR)
    assert not ans["refused"] and ans["sources"][0]["source"] == "salary_bands_2026.csv"


# ---------- routes ----------


class StubAnswerer:
    async def stream(self, question, scope):
        yield {"type": "retrieval", "standalone_question": question, "rewritten": False,
               "passages": 1}  # fmt: skip
        for w in ["Hotels ", "cost ", "£180 ", "[S1]."]:
            yield {"type": "token", "text": w}
        yield {"type": "done", "answer": {"refused": False, "sources": [{
            "id": "S1", "source": "travel.docx", "title": "Travel", "page": None,
            "heading_path": ["Travel", "3. Hotels"], "url": "/documents/x/file",
            "snippet": "The maximum hotel cost"}]}}  # fmt: skip


@pytest.fixture
def dev_api(monkeypatch):
    import app.api.dev_ask as dev

    async def fake_scope(_sm, username):
        if username != "hr_manager":
            from app.core.access import AccessDenied

            raise AccessDenied(f"unknown user '{username}'")
        return HR

    monkeypatch.setattr(dev, "load_scope", fake_scope)
    monkeypatch.setattr(dev, "get_sessionmaker", lambda: None)
    monkeypatch.setattr(dev, "get_answerer", lambda: StubAnswerer())
    from app.main import create_app

    return TestClient(create_app())


def test_dev_ask_streams_text_with_sources(dev_api):
    resp = dev_api.get("/dev/ask", params={"q": "hotel?"})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/plain")
    assert resp.text.startswith("Hotels cost £180 [S1].")
    assert "[S1] travel.docx — 3. Hotels  →  http://testserver/documents/x/file" in resp.text


def test_dev_ask_sse(dev_api):
    resp = dev_api.get("/dev/ask", params={"q": "hotel?", "format": "sse"})
    events = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data:")]
    assert [e["type"] for e in events] == ["retrieval"] + ["token"] * 4 + ["done"]


def test_dev_ask_unknown_user_is_refused(dev_api):
    assert dev_api.get("/dev/ask", params={"q": "x", "user": "nobody"}).status_code == 403


def test_dev_ask_not_available_outside_development(monkeypatch):
    from app.core.config import get_settings
    from app.main import create_app

    monkeypatch.setattr(get_settings(), "app_env", "production")
    assert TestClient(create_app()).get("/dev/ask", params={"q": "x"}).status_code == 404


def test_original_file_route(tmp_path, monkeypatch):
    import uuid

    from app.core.config import get_settings
    from app.core.db import get_session
    from app.core.models import Document
    from app.main import create_app

    (tmp_path / "ab").mkdir()
    (tmp_path / "ab" / "abc.pdf").write_bytes(b"%PDF-1.4 test")
    docs = {
        "good": Document(id=uuid.uuid4(), filename="policy.pdf", storage_path="ab/abc.pdf"),
        "escape": Document(id=uuid.uuid4(), filename="x.pdf", storage_path="../../etc/passwd"),
        "missing": Document(id=uuid.uuid4(), filename="y.pdf", storage_path=None),
    }

    class Session:
        async def get(self, _model, doc_id):
            return next((d for d in docs.values() if d.id == doc_id), None)

    async def session():
        yield Session()

    monkeypatch.setattr(get_settings(), "upload_dir", tmp_path)
    app = create_app()
    app.dependency_overrides[get_session] = session
    api = TestClient(app)
    resp = api.get(f"/documents/{docs['good'].id}/file")
    assert resp.status_code == 200 and resp.content == b"%PDF-1.4 test"
    assert 'filename="policy.pdf"' in resp.headers["content-disposition"]
    assert api.get(f"/documents/{docs['escape'].id}/file").status_code == 404
    assert api.get(f"/documents/{docs['missing'].id}/file").status_code == 404
    assert api.get(f"/documents/{uuid.uuid4()}/file").status_code == 404
