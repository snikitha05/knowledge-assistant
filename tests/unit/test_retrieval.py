"""Step 3 retrieval pieces: prompts, Ollama client, follow-up rewrite, re-ranker, cut-off, cache."""

import json
from pathlib import Path

import httpx
import pytest
import yaml

from app.core.access import AccessScope
from app.core.config import Settings
from app.generation.llm import LLMError, OllamaClient, strip_thinking
from app.generation.prompts import PromptError, load_prompt, parse_prompt
from app.guardrails.messages import load_messages
from app.retrieval.cache import RetrievalCache, normalise_question
from app.retrieval.reranker import Reranker
from app.retrieval.rewriter import QuestionRewriter, clean_rewrite, format_history
from tests.unit.retrieval_fakes import FakeLLM, FakeRedis, build_retriever, build_store, settings

PROMPTS = Path(__file__).parents[2] / "prompts"
HR = AccessScope.of("hr_manager", ["HR", "admin", "hr"], ["all"])
STAFF = AccessScope.of("staff_member", ["staff"], ["General", "IT"])
HISTORY = [{"role": "user", "content": "Who is the Head of IT?"},
           {"role": "assistant", "content": "Daniel Reyes."}]  # fmt: skip


@pytest.fixture(scope="module")
def s():
    return settings()


@pytest.fixture(scope="module")
def store(s):
    return build_store(s)


# ---------- prompts ----------


def test_every_prompt_file_has_a_version():
    files = list(PROMPTS.glob("*.yaml"))
    assert files
    for f in files:
        if "messages" in yaml.safe_load(f.read_text()):  # user-facing texts (guardrails)
            assert load_messages(f.stem, PROMPTS).version >= 1
        else:
            assert load_prompt(f.stem, PROMPTS).version >= 1


def test_rewrite_prompt_renders():
    p = load_prompt(Settings(_env_file=None).rewrite_prompt, PROMPTS)
    msgs = p.render(history="User: hi", question="and then?")
    assert [m["role"] for m in msgs] == ["system", "user"]
    assert "User: hi" in msgs[1]["content"] and "and then?" in msgs[1]["content"]
    assert p.tag == f"rewrite@{p.version}"


BAD_PROMPTS = [
    {"system": "x", "user": "y"},
    {"version": "1", "system": "x", "user": "y"},
    {"version": 1, "system": "", "user": "y"},
    [],
]


@pytest.mark.parametrize("data", BAD_PROMPTS)
def test_bad_prompts_are_rejected(data):
    with pytest.raises(PromptError):
        parse_prompt(data, "bad")


def test_missing_placeholder_is_a_clear_error():
    p = parse_prompt({"version": 1, "system": "s", "user": "{history} {question}"}, "t")
    with pytest.raises(PromptError, match="question"):
        p.render(history="h")


# ---------- Ollama client ----------


async def test_ollama_client_sends_no_thinking_and_strips_think_tags():
    sent = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "<think>hmm</think> Answer."}})

    llm = OllamaClient(Settings(_env_file=None), transport=httpx.MockTransport(handler))
    assert await llm.chat([{"role": "user", "content": "q"}]) == "Answer."
    assert sent["think"] is False and sent["stream"] is False
    assert sent["options"]["temperature"] == 0.0


async def test_ollama_client_retries_then_fails():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(500)

    s = Settings(_env_file=None, llm_retries=1)
    with pytest.raises(LLMError):
        await OllamaClient(s, transport=httpx.MockTransport(handler)).chat([])
    assert len(calls) == 2


def test_strip_thinking():
    assert strip_thinking("<think>\na\n</think>\n\nB") == "B"


# ---------- follow-up rewrite ----------


async def test_no_history_skips_the_llm(s):
    llm = FakeLLM("should not be used")
    r = await QuestionRewriter(llm, s).rewrite("  What is the VPN address? ", [])
    assert (r.question, r.rewritten, llm.messages) == ("What is the VPN address?", False, [])


async def test_follow_up_is_rewritten_with_history(s):
    llm = FakeLLM('Standalone question: "What is Daniel Reyes\'s phone extension?"')
    r = await QuestionRewriter(llm, s).rewrite("What is his extension?", HISTORY)
    assert r.rewritten and r.question == "What is Daniel Reyes's phone extension?"
    sent = llm.messages[0][1]["content"]
    assert "User: Who is the Head of IT?" in sent and "Assistant: Daniel Reyes." in sent


async def test_rewrite_failure_falls_back_to_the_question(s):
    r = await QuestionRewriter(FakeLLM(error=LLMError("down")), s).rewrite("and him?", HISTORY)
    assert (r.question, r.rewritten, r.note) == ("and him?", False, "rewrite failed")


@pytest.mark.parametrize("reply", ["", "   ", "x" * 600])
async def test_unusable_rewrite_falls_back(s, reply):
    r = await QuestionRewriter(FakeLLM(reply), s).rewrite("and him?", HISTORY)
    assert r.question == "and him?" and not r.rewritten


def test_history_keeps_only_recent_turns():
    hist = [{"role": "user", "content": f"q{i}"} for i in range(10)]
    hist.append({"role": "system", "content": "ignored"})
    text = format_history(hist, 3)
    assert text.splitlines() == ["User: q8", "User: q9"]
    assert format_history(hist, 0) == ""


def test_clean_rewrite():
    assert clean_rewrite('Question: "Is it?"') == "Is it?"


# ---------- re-ranker (fake model) ----------


class _Enc(dict):
    pass


class FakeTokenizer:
    def __call__(self, questions, passages, **kw):
        import torch

        return _Enc(input_ids=torch.tensor([[len(p)] for p in passages]))


class FakeModel:
    def __call__(self, input_ids):

        class Out:
            logits = (input_ids.float() - 5.0).view(-1, 1)

        return Out()


def test_reranker_scores_are_sigmoid_in_order_and_batched():
    s = Settings(_env_file=None, reranker_batch_size=2)
    r = Reranker(s, model=FakeModel(), tokenizer=FakeTokenizer(), device="cpu")
    scores = r.score("q", ["aaaaa", "aaaaaaaaaa", "a"])  # logits 0, 5, -4
    assert scores[0] == pytest.approx(0.5)
    assert scores[1] > 0.99 and scores[2] < 0.02
    assert r.score("q", []) == []


# ---------- retriever: re-rank, cut-off ----------


async def test_results_are_reranked_and_cut_off(s, store):
    r = await build_retriever(s, store).retrieve("What is the VPN server address?", STAFF)
    assert r.passages[0].payload["source"] == "remote_access_vpn_guide.docx"
    scores = [p.rerank_score for p in r.passages]
    assert scores == sorted(scores, reverse=True)
    assert all(sc >= s.rerank_min_score for sc in scores)
    assert len(r.passages) <= s.rerank_top_k and r.candidates >= len(r.passages)


async def test_off_topic_question_is_refused(s, store):
    r = await build_retriever(s, store).retrieve("What is the CEO's favourite colour?", HR)
    assert r.refused and r.passages == [] and r.candidates > 0


async def test_top_k_limits_passages(store):
    s = settings(rerank_min_score=0.0, rerank_top_k=2)
    r = await build_retriever(s, store).retrieve("leave", HR)
    assert len(r.passages) == 2


async def test_follow_up_is_searched_as_the_rewritten_question(s, store):
    llm = FakeLLM("What is the VPN server address?")
    r = await build_retriever(s, store, llm=llm).retrieve("and the address?", STAFF, HISTORY)
    assert r.rewritten and r.standalone_question == "What is the VPN server address?"
    assert r.passages[0].payload["source"] == "remote_access_vpn_guide.docx"


# ---------- cache ----------


def test_question_normalisation():
    assert normalise_question("  What's the VPN  address?? ") == "whats the vpn address"
    assert normalise_question("Hotel cap £180") == "hotel cap £180"


def test_cache_key_depends_on_everything_it_should(s):
    c = RetrievalCache(FakeRedis(), s)
    k = c.key("What is the VPN?", STAFF, "rewrite@1", "3")
    assert k.startswith(s.retrieval_cache_prefix)
    assert k == c.key("what is the vpn", STAFF, "rewrite@1", "3")
    assert k == c.key("what is the vpn", AccessScope.of("other", ["STAFF"], ["it", "general"]),
                      "rewrite@1", "3")  # same access groups → same entry  # fmt: skip
    assert k != c.key("What is the VPN?", HR, "rewrite@1", "3")
    assert k != c.key("What is the VPN?", STAFF, "rewrite@2", "3")
    assert k != c.key("What is the VPN?", STAFF, "rewrite@1", "4")


async def test_second_identical_question_is_a_cache_hit(s, store):
    redis = FakeRedis()
    ret = build_retriever(s, store, redis=redis)
    first = await ret.retrieve("What is the VPN server address?", STAFF)
    embeds, reranks = ret.embedder.calls, ret.reranker.calls
    second = await ret.retrieve("what is the VPN server address", STAFF)
    assert not first.cached and second.cached
    assert (ret.embedder.calls, ret.reranker.calls) == (embeds, reranks)  # search skipped
    assert [p.id for p in second.passages] == [p.id for p in first.passages]
    assert set(redis.ttl.values()) == {s.retrieval_cache_ttl_seconds}


async def test_refusals_are_cached_too(s, store):
    ret = build_retriever(s, store)
    await ret.retrieve("canteen menu on Friday", HR)
    again = await ret.retrieve("canteen menu on Friday", HR)
    assert again.cached and again.refused


async def test_invalidate_clears_entries_and_bumps_version(s, store):
    redis = FakeRedis()
    ret = build_retriever(s, store, redis=redis)
    await ret.retrieve("What is the VPN server address?", STAFF)
    before = await ret.cache.index_version()
    assert await ret.cache.invalidate() == 1
    assert await ret.cache.index_version() != before
    assert not [k for k in redis.data if k.startswith(s.retrieval_cache_prefix)]
    assert not (await ret.retrieve("What is the VPN server address?", STAFF)).cached


async def test_broken_redis_never_breaks_search(s, store):
    ret = build_retriever(s, store, redis=FakeRedis(broken=True))
    r = await ret.retrieve("What is the VPN server address?", STAFF)
    assert r.passages and not r.cached
    assert await ret.cache.invalidate() == 0


async def test_cache_can_be_switched_off(store):
    s = settings(retrieval_cache_enabled=False)
    ret = build_retriever(s, store)
    await ret.retrieve("vpn", STAFF)
    assert not (await ret.retrieve("vpn", STAFF)).cached


# ---------- access scope ----------


def test_scope_is_normalised():
    sc = AccessScope.of("u", [" HR", "hr", "Admin"], ["IT", "general"])
    assert sc.roles == ("admin", "hr") and sc.departments == ("general", "it")


def test_all_departments_scope_has_no_department_condition(s):
    keys = [getattr(c, "key", None) for c in HR.qdrant_filter(s).must]
    assert keys == [None, "allowed_roles"]  # None: the "company document" (no owner) condition


def test_can_read_rule(s):
    salary = {"department": "HR", "allowed_roles": ["admin", "hr"]}
    leave = {"department": "HR", "allowed_roles": ["all"]}
    vpn = {"department": "IT", "allowed_roles": ["all"]}
    it_admin_only = {"department": "IT", "allowed_roles": ["admin"]}
    assert HR.can_read(salary, s) and HR.can_read(leave, s)
    assert not STAFF.can_read(salary, s) and not STAFF.can_read(leave, s)
    assert STAFF.can_read(vpn, s) and not STAFF.can_read(it_admin_only, s)


def test_demo_users_in_config():
    users = {u["username"]: u for u in Settings(_env_file=None).demo_users}
    hr = AccessScope.of("hr_manager", users["hr_manager"]["roles"],
                        users["hr_manager"]["departments"])  # fmt: skip
    staff = AccessScope.of("staff_member", users["staff_member"]["roles"],
                           users["staff_member"]["departments"])  # fmt: skip
    assert hr.all_departments() and "hr" in hr.roles
    assert "hr" not in staff.departments and "finance" not in staff.departments
    assert "hr" not in staff.roles and "admin" not in staff.roles
