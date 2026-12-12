"""Evaluation (Step 8): scores, quality gate, scorecards and the runner, without any models."""

import json
from types import SimpleNamespace

import pytest

from app.core.access import AccessScope
from app.core.config import Settings, get_settings
from app.generation.answer import AnswerResult, Source
from app.retrieval.retriever import Passage, RetrievalResult
from eval import gate, report
from eval.golden import GoldenItem
from eval.judge import plain, score_row
from eval.metrics import (
    cost,
    percentile,
    permission_leaks,
    quality,
    recall_at_k,
    reciprocal_rank,
    summarize,
)
from eval.run import RecordingRetriever, answer_one, build_results, write_reports

S = get_settings()


def row(id="q1", type="factual", should_refuse=False, refused=False, expected=("a.pdf",),
        retrieved=("a.pdf",), cited=("a.pdf",), faith=1.0, correct=1.0, seconds=10.0,
        readable=True, **kw):  # fmt: skip
    return {
        "id": id, "type": type, "user": "hr_manager", "question": f"question {id}?",
        "should_refuse": should_refuse, "expected_sources": list(expected),
        "expected_answer": "x", "refused": refused, "reason": "no_passages" if refused else "",
        "answer": "" if refused else "An answer [S1].",
        "retrieved": [{"source": s, "score": 0.9, "readable": readable} for s in retrieved],
        "cited_sources": [] if refused else list(cited),
        "tokens": {"answer": {"prompt": 1000, "completion": 50}},
        "timings_ms": {"llm_first_token": 1500.0}, "seconds": seconds, "error": None,
        "faithfulness": None if refused else faith,
        "answer_correctness": None if refused or should_refuse else correct, **kw,
    }  # fmt: skip


# ---------------------------------------------------------------- search scores
def test_recall_at_k_counts_expected_documents_in_the_first_k():
    assert recall_at_k(["a", "b", "c"], ["a"], 5) == 1.0
    assert recall_at_k(["x", "y", "z", "q", "r", "a"], ["a"], 5) == 0.0  # 6th place is too late
    assert recall_at_k(["a", "x"], ["a", "b"], 5) == 0.5  # multi-document question
    assert recall_at_k(["a", "a", "b"], ["a", "b"], 5) == 1.0
    assert recall_at_k([], ["a"], 5) == 0.0


def test_reciprocal_rank_uses_the_first_right_passage():
    assert reciprocal_rank(["a", "b"], ["a"], 5) == 1.0
    assert reciprocal_rank(["x", "a"], ["a"], 5) == 0.5
    assert reciprocal_rank(["x", "y", "b", "a"], ["a", "b"], 5) == pytest.approx(1 / 3)
    assert reciprocal_rank(["x"], ["a"], 5) == 0.0


def test_percentile_interpolates():
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([10], 95) == 10
    assert percentile([], 50) is None
    assert percentile(list(range(1, 101)), 95) == pytest.approx(95.05)


# ---------------------------------------------------------------- answer and refusal scores
def test_quality_scores_on_a_0_to_100_scale():
    rows = [
        row("a", faith=1.0, correct=0.8),
        row("b", retrieved=("x.pdf", "a.pdf"), faith=0.5, correct=0.4, cited=("x.pdf",)),
        row("c", refused=True, retrieved=()),  # wrong refusal: nothing found
        row("d", type="unanswerable", should_refuse=True, expected=(), refused=True),
        row(
            "e",
            type="unanswerable",
            should_refuse=True,
            expected=(),
            refused=False,
            retrieved=("z.pdf",),
            cited=("z.pdf",),
            faith=0.0,
        ),  # fmt: skip
    ]
    q = quality(rows, 5)
    assert q["recall_at_k"] == pytest.approx(66.7)  # a and b found it, c didn't
    assert q["mrr"] == pytest.approx(50.0)  # (1 + 0.5 + 0) / 3
    assert q["faithfulness"] == pytest.approx(50.0)  # a, b, e (refusals not judged)
    assert q["answer_correctness"] == pytest.approx(40.0)  # (0.8 + 0.4 + 0 for c) / 3
    assert q["citation_accuracy"] == pytest.approx(50.0)  # a right, b wrong (e not answerable)
    assert q["cited_answers"] == 100.0
    assert q["refusal_accuracy"] == pytest.approx(60.0)  # a, b, d right; c, e wrong
    assert q["correct_refusals"] == 50.0
    assert q["answered_rate"] == pytest.approx(66.7)


def test_metrics_without_data_are_none_not_zero():
    q = quality([row("d", type="unanswerable", should_refuse=True, expected=(), refused=True)], 5)
    assert q["recall_at_k"] is None and q["faithfulness"] is None
    assert q["refusal_accuracy"] == 100.0


def test_permission_leaks_are_found():
    rows = [row("ok"), row("leak", readable=False)]
    assert permission_leaks(rows) == ["leak"]


def test_cost_counts_tokens_and_money():
    rows = [row("a"), row("b")]
    rows[0]["tokens"]["rewrite"] = {"prompt": 100, "completion": 10}
    free = cost(rows, S)
    assert free["tokens_in"] == 2100 and free["tokens_out"] == 110 and free["money_total"] == 0
    priced = cost(rows, Settings(eval_price_per_million_input_tokens=1.0,
                                 eval_price_per_million_output_tokens=10.0))  # fmt: skip
    assert priced["money_total"] == pytest.approx((2100 * 1 + 110 * 10) / 1e6, abs=1e-4)


def test_summary_has_speed_types_counts_and_worst():
    rows = [row("a", seconds=5), row("b", seconds=15, correct=0.1),
            row("c", type="table", refused=True, seconds=2)]  # fmt: skip
    s = summarize(rows, S)
    assert s["speed"]["median_seconds"] == 5 and s["speed"]["first_word_median_seconds"] == 1.5
    assert set(s["by_type"]) == {"factual", "table"} and s["by_type"]["factual"]["n"] == 2
    assert s["counts"]["wrong_refusals"] == 1
    assert [w["id"] for w in s["worst"]] == ["c", "b"]  # wrong refusal first, then low score
    assert "refused" in s["worst"][0]["problem"]


# ---------------------------------------------------------------- the gate
def results_with(metrics: dict | None = None, p95=20.0, leaks=(), subset="quick", ids=("q1",)):
    base = {"recall_at_k": 90.0, "mrr": 80.0, "faithfulness": 90.0, "answer_correctness": 70.0,
            "citation_accuracy": 95.0, "cited_answers": 100.0, "refusal_accuracy": 95.0,
            "correct_refusals": 90.0, "answered_rate": 98.0}  # fmt: skip
    return {"subset": subset, "run": "run-x", "created": "now", "question_ids": list(ids),
            "setup": {}, "summary": {"metrics": {**base, **(metrics or {})},
                                     "permission_leaks": list(leaks),
                                     "speed": {"p95_seconds": p95}}}  # fmt: skip


def test_gate_passes_without_baseline_and_says_so():
    g = gate.check(results_with(), None, S)
    assert g.passed and "baseline" in g.notes[0]


def test_gate_fails_on_a_drop_of_more_than_2_points():
    baseline = results_with()
    assert gate.check(results_with({"mrr": 78.1}), baseline, S).passed  # 1.9 points
    assert gate.check(results_with({"mrr": 78.0}), baseline, S).passed  # exactly 2
    g = gate.check(results_with({"mrr": 77.9}), baseline, S)
    assert not g.passed and "mrr dropped 2.1 points" in g.failures[0]
    assert g.changes["mrr"] == {"baseline": 80.0, "now": 77.9, "change": -2.1}


def test_gate_ignores_drops_in_metrics_that_are_not_gated():
    assert "cited_answers" not in S.eval_gated_metrics
    assert gate.check(results_with({"cited_answers": 50.0}), results_with(), S).passed


def test_gate_fails_on_floors_leaks_missing_scores_and_slowdowns():
    baseline = results_with()
    assert not gate.check(results_with({"faithfulness": 84.0}), None, S).passed  # floor 85
    assert not gate.check(results_with(leaks=["perm-01"]), None, S).passed
    assert not gate.check(results_with({"answer_correctness": None}), baseline, S).passed
    assert gate.check(results_with(p95=29.0), baseline, S).passed  # +45%
    slow = gate.check(results_with(p95=31.0), baseline, S)  # +55%
    assert not slow.passed and "slower" in slow.failures[0]


def test_gate_limits_come_from_config():
    strict = Settings(eval_max_drop_points=0.5, eval_min_scores={})
    assert not gate.check(results_with({"mrr": 79.0}), results_with(), strict).passed
    assert S.eval_max_drop_points == 2.0 and S.eval_max_permission_leaks == 0


def test_gate_notes_a_changed_question_set():
    g = gate.check(results_with(ids=("q1", "q2")), results_with(ids=("q1",)), S)
    assert any("differ" in n for n in g.notes)


def test_baselines_are_kept_per_subset(tmp_path):
    s = Settings(eval_reports_dir=tmp_path)
    gate.save_baseline(results_with(subset="quick"), s)
    assert gate.load_baseline(s, "quick")["subset"] == "quick"
    assert gate.load_baseline(s, "all") is None
    assert (tmp_path / "baseline_quick.json").exists()


# ---------------------------------------------------------------- judge
class FakeJudge:
    def __init__(self, fail: bool = False):
        self.fail, self.calls = fail, []

    async def faithfulness(self, question, answer, contexts):
        self.calls.append("faithfulness")
        if self.fail:
            raise ValueError("bad JSON from the judge")
        return 0.75

    async def correctness(self, question, answer, reference, points=None):
        self.calls.append("correctness")
        return float("nan") if self.fail else 0.5


def test_plain_answer_has_no_citation_markers():
    assert plain("Leave is 25 days [S1] [S2]. Ask HR [S3].") == "Leave is 25 days. Ask HR."


async def test_score_row_judges_answers_but_not_refusals():
    s = Settings(eval_judge_retries=0)
    judge = FakeJudge()
    r = row("a")
    r["contexts"] = ["passage"]
    assert await score_row(judge, r, s) == {"faithfulness": 0.75, "answer_correctness": 0.5,
                                            "judge_errors": []}  # fmt: skip
    unans = row("u", type="unanswerable", should_refuse=True, expected=())
    unans["contexts"] = ["passage"]
    out = await score_row(judge, unans, s)
    assert out["faithfulness"] == 0.75 and out["answer_correctness"] is None
    judge.calls.clear()
    assert (await score_row(judge, row("r", refused=True), s))["faithfulness"] is None
    assert judge.calls == []


async def test_a_failing_judge_is_recorded_not_fatal():
    r = row("a")
    r["contexts"] = ["passage"]
    out = await score_row(FakeJudge(fail=True), r, Settings(eval_judge_retries=1))
    assert out["faithfulness"] is None and out["answer_correctness"] is None
    assert len(out["judge_errors"]) == 2 and "bad JSON" in out["judge_errors"][0]


# ---------------------------------------------------------------- runner (fake pipeline)
def passage(source: str, department: str = "HR", roles=("all",)) -> Passage:
    return Passage(id=source, rerank_score=0.9, search_score=0.5,
                   payload={"source": source, "text": f"text of {source}", "heading_text": "H",
                            "department": department, "allowed_roles": list(roles)})  # fmt: skip


class FakeRetriever:
    cache = None

    def __init__(self, passages):
        self.passages = passages

    async def retrieve(self, question, scope, history=None, trace=None):
        return RetrievalResult(question, question, False, list(self.passages))


class FakeAnswerer:
    def __init__(self, retriever, refuse=False):
        self.retriever, self.refuse, self.asked = retriever, refuse, []

    async def answer(self, question, scope, history=None):
        self.asked.append((question, history))
        r = await self.retriever.retrieve(question, scope, history)
        src = Source("S1", 1, "d1", "T", r.passages[0].payload["source"], [], None, "", "", 0.9)
        return AnswerResult(question, question, "Refused." if self.refuse else "Yes [S1].",
                            refused=self.refuse, reason="no_supported_sentences" if self.refuse
                            else "", sources=[] if self.refuse else [src],
                            tokens={"answer": {"prompt": 900, "completion": 40}},
                            timings_ms={"llm_first_token": 800.0, "total": 4000.0})  # fmt: skip


class FakeGuard:
    def __init__(self, allowed=True):
        self.allowed = allowed

    async def check(self, question, roles=()):
        return SimpleNamespace(allowed=self.allowed, masked_question=question,
                               search_question="", reason="" if self.allowed else "topic",
                               message="Sorry, I can only help with company documents.",
                               timings_ms={"total": 12.0})  # fmt: skip


ITEM = GoldenItem(
    id="fact-01",
    type="factual",
    user="staff_member",
    question="Anchor days?",
    expected_answer="Tuesday and Thursday",
    expected_sources=["a.html"],
    facts=["Tuesday"],
    history=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
)
STAFF = AccessScope.of("staff_member", ["staff"], ["General", "IT"])


async def test_answer_one_records_passages_citations_tokens_and_time():
    rec = RecordingRetriever(FakeRetriever([passage("a.html", "General"), passage("b.pdf", "IT")]))
    answerer = FakeAnswerer(rec)
    out = await answer_one(ITEM, STAFF, answerer, FakeGuard(), rec, S)
    assert out["refused"] is False and out["answer"] == "Yes [S1]."
    assert [p["source"] for p in out["retrieved"]] == ["a.html", "b.pdf"]
    assert all(p["readable"] for p in out["retrieved"])
    assert out["contexts"][0].startswith("H\ntext of a.html")
    assert out["cited_sources"] == ["a.html"]
    assert out["tokens"]["answer"]["prompt"] == 900 and out["timings_ms"]["guard"] == 12.0
    assert out["seconds"] is not None and out["error"] is None
    assert answerer.asked[0][1] == ITEM.history  # follow-ups keep their history


async def test_answer_one_flags_a_passage_the_user_may_not_read():
    rec = RecordingRetriever(FakeRetriever([passage("salary.csv", "HR", roles=("hr",))]))
    out = await answer_one(ITEM, STAFF, FakeAnswerer(rec), FakeGuard(), rec, S)
    assert out["retrieved"][0]["readable"] is False
    assert permission_leaks([{**out, "id": "x"}]) == ["x"]


async def test_answer_one_blocked_question_and_errors():
    rec = RecordingRetriever(FakeRetriever([passage("a.html", "General")]))
    blocked = await answer_one(ITEM, STAFF, FakeAnswerer(rec), FakeGuard(allowed=False), rec, S)
    assert blocked["refused"] and blocked["reason"] == "blocked_topic" and not blocked["retrieved"]

    class Broken(FakeAnswerer):
        async def answer(self, *a, **k):
            raise RuntimeError("Qdrant is down")

    err = await answer_one(ITEM, STAFF, Broken(rec), FakeGuard(), rec, S)
    assert err["refused"] and err["reason"] == "error" and "Qdrant is down" in err["error"]


def test_build_results_saves_first_baseline_and_writes_reports(tmp_path):
    s = Settings(eval_reports_dir=tmp_path)
    run_dir = tmp_path / "20261212_120000_quick"
    run_dir.mkdir()
    rows = [row("a"), row("b", type="unanswerable", should_refuse=True, expected=(),
                          refused=True)]  # fmt: skip
    (run_dir / "answers.jsonl").write_text(
        "".join(json.dumps({k: v for k, v in r.items()
                            if k not in ("faithfulness", "answer_correctness")}) + "\n"
                for r in rows))  # fmt: skip
    (run_dir / "judged.jsonl").write_text(
        json.dumps({"id": "a", "faithfulness": 0.9, "answer_correctness": 0.8, "judge_errors": []})
        + "\n"
    )
    meta = {"subset": "quick", "created": "2026-12-12T12:00:00"}
    results = build_results(run_dir, meta, s)
    assert results["summary"]["metrics"]["faithfulness"] == 90.0
    assert results["gate"]["passed"] and (tmp_path / "baseline_quick.json").exists()
    page = write_reports(run_dir, results, s)
    text = page.read_text()
    assert "PASS" in text and "Answers stick to the passages" in text
    assert (tmp_path / "latest_quick.md").exists()
    # second run: compared with the baseline, a big drop fails
    (run_dir / "judged.jsonl").write_text(
        json.dumps({"id": "a", "faithfulness": 0.5, "answer_correctness": 0.8, "judge_errors": []})
        + "\n"
    )
    again = build_results(run_dir, meta, s)
    assert not again["gate"]["passed"]
    assert "FAIL" in report.terminal(again) and "faithfulness dropped 40" in report.terminal(again)
    assert "Why it failed" in report.markdown(again)


def test_trial_runs_never_become_the_baseline(tmp_path):
    s = Settings(eval_reports_dir=tmp_path)
    run_dir = tmp_path / "20261212_120000_trial2_quick"
    run_dir.mkdir()
    (run_dir / "answers.jsonl").write_text(json.dumps(row("a")) + "\n")
    results = build_results(run_dir, {"subset": "quick", "created": "x", "trial": True}, s)
    assert not (tmp_path / "baseline_quick.json").exists()
    assert "Trial" in results["gate"]["notes"][0]


# ---------------------------------------------------------------- Step 9: key points, focus runs
def test_points_score_counts_true_verdicts():
    from eval.judge import points_score

    assert points_score([True, False], ["a", "b"]) == 0.5
    assert points_score(["true", "yes", False], ["a", "b", "c"]) == pytest.approx(2 / 3)
    with_evidence = [{"point": 1, "evidence": "25 days", "present": True},
                     {"point": 2, "evidence": "none", "present": False}]  # fmt: skip
    assert points_score(with_evidence, ["a", "b"]) == 0.5
    with pytest.raises(ValueError):
        points_score([True], ["a", "b"])  # a verdict missing is an error, not a guess


def test_parse_json_list_tolerates_text_around_the_json():
    from eval.points import parse_json_list

    assert parse_json_list('Sure: {"verdicts": [true, false]} done', "verdicts") == [True, False]
    with pytest.raises(ValueError):
        parse_json_list("no json here", "verdicts")
    with pytest.raises(ValueError):
        parse_json_list('{"other": 1}', "verdicts")


def test_points_for_ignores_points_made_for_an_old_expected_answer():
    from eval.points import points_for

    table = {"q": {"expected": "£180 per night.", "points": ["£180 per night"]}}
    assert points_for(table, "q", "£180 per night.") == ["£180 per night"]
    assert points_for(table, "q", "£190 per night.") is None
    assert points_for(table, "missing", "x") is None


def test_every_answerable_golden_question_has_current_key_points():
    from eval.golden import load_golden
    from eval.points import load_points, points_for

    s = Settings()
    table = load_points(s)
    missing = [
        i.id
        for i in load_golden(s.eval_golden_path)
        if not i.should_refuse and not points_for(table, i.id, i.expected_answer)
    ]
    assert not missing, f"run `uv run python -m eval.points` for {missing}"


async def test_points_judge_scores_with_the_key_points():
    from eval.judge import RagasJudge

    judge = RagasJudge.__new__(RagasJudge)
    judge.settings = Settings(eval_correctness_method="points")
    sent = []

    async def chat(messages):
        sent.append(messages[-1]["content"])
        return '{"verdicts": [true, false]}'

    judge.chat = chat
    score = await judge.correctness("Q?", "London is £180 [S1].", "ref", ["£180", "£60 more"])
    assert score == 0.5
    assert "1. £180" in sent[0] and "2. £60 more" in sent[0] and "[S1]" not in sent[0]
    with pytest.raises(ValueError):
        await judge.correctness("Q?", "A", "ref", None)


def test_weak_ids_picks_wrong_calls_and_low_scores(tmp_path):
    from eval.run import weak_ids

    rows = [row("good"), row("low"), row("wrong", refused=True)]
    (tmp_path / "answers.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    judged = [
        {"id": "good", "faithfulness": 1.0, "answer_correctness": 0.9, "judge_errors": []},
        {"id": "low", "faithfulness": 1.0, "answer_correctness": 0.5, "judge_errors": []},
    ]
    (tmp_path / "judged.jsonl").write_text("".join(json.dumps(j) + "\n" for j in judged))
    assert weak_ids(tmp_path, 0.8) == ["low", "wrong"]


def test_sweep_replay_applies_candidates_top_k_and_cutoff():
    from eval.sweep import replay

    rows = [
        {"id": "a", "should_refuse": False, "expected_sources": ["x.pdf"], "passages": [
            {"source": "y.pdf", "rerank": 0.9, "search_rank": 5, "tokens": 100},
            {"source": "x.pdf", "rerank": 0.04, "search_rank": 0, "tokens": 100}]},
        {"id": "u", "should_refuse": True, "expected_sources": [], "passages": [
            {"source": "y.pdf", "rerank": 0.03, "search_rank": 0, "tokens": 50}]},
    ]  # fmt: skip
    loose = replay(rows, candidates=10, top_k=5, cutoff=0.0, k=5)
    assert loose["recall"] == 100 and loose["mrr"] == 50 and loose["refusable_empty"] == 0
    strict = replay(rows, candidates=10, top_k=5, cutoff=0.05, k=5)
    assert strict["recall"] == 0 and strict["refusable_empty"] == 1
    few = replay(rows, candidates=3, top_k=5, cutoff=0.0, k=5)  # y.pdf (search rank 5) not fetched
    assert few["mrr"] == 100 and few["passages"] == 1.0


# ---------------------------------------------------------------- Step 9: DSPy helpers
def test_dspy_split_keeps_the_quick_set_held_out():
    from eval.dspy_optimize import split
    from eval.golden import load_golden

    items = load_golden(Settings().eval_golden_path)
    train, held = split(items)
    assert {i.id for i in held} == {i.id for i in items if i.quick}
    assert not ({i.id for i in train} & {i.id for i in held})
    assert len(train) + len(held) == len(items)


def test_dspy_key_tokens_are_numbers_and_names():
    from eval.dspy_optimize import key_tokens

    toks = key_tokens(["London has the most (220 desks)", "Berlin has the fewest (45)"])
    assert {"London", "220", "Berlin", "45"} <= set(toks)
    assert "£5000" in key_tokens(["£5,000 in total"])


def test_dspy_score_answer_uses_the_citation_checker():
    from eval.dspy_optimize import score_answer

    s = Settings()
    passages = ["Hotels\n| London | £180 |\n| Manchester | £120 |"]
    q = "Is the hotel cap higher in London or Manchester, and by how much?"
    good = "London's cap is £180 and Manchester's is £120 [S1]. London is £60 higher [S1]."
    pts = ["London's cap is £60 higher than Manchester's"]
    assert score_answer(good, passages, q, False, pts, s) == 1.0
    assert score_answer("London is £60 higher.", passages, q, False, pts, s) == 0.0  # no citation
    refusal = "I couldn't find this in the documents."
    assert score_answer(refusal, passages, q, True, None, s) == 1.0
    assert score_answer(good, passages, q, True, None, s) == 0.0
