# Experiments (Step 9: prompt and settings optimisation)

Rule: a change is kept only if `make eval` (the 50 quick golden questions) improves with no gated
metric below its limit and answers don't get much slower. Ideas are first tried on the questions
that went wrong ("focus runs", answers only, a few minutes each); only the most promising go
through a full 50-question run (about 45 minutes with judging; at most 3 full runs).

## 1. Scoring check (is the judge fair?)

Ragas answer correctness, judged by qwen3:8b, gave correct answers low scores, because it counts
every extra true detail as wrong and the 8B judge splits statements unreliably:

| Question | Answer (correct) | Ragas correctness |
|---|---|---:|
| table-22 Dublin office address and phone | both exactly right | 0.50 |
| multi-01 security training + closure days | both right (dates written 2027-12-29) | 0.50 |
| multi-07 meal allowance "there" (Dublin) | €55 for Dublin, plus the other cities | 0.29 |
| multi-12 Manchester closure, who to ask | right, plus the extension number | 0.57 |
| comp-06 parental leave primary vs secondary | right, plus extra detail | 0.67 |

**Fix: "key points" correctness** (`eval_correctness_method = "points"`, `eval/judge.py`).
Each expected answer was split once into 1-4 key points (`eval/answer_points.json`, written by
`eval/points.py`, all 122 read and 15 corrected by hand, e.g. comp-03 had lost the "£60
difference"). The judge (`prompts/judge_correctness.yaml` v2) quotes, for each point, the words of
the answer that state it, then says present / not present. Score = share of points present.
Extra true details are not penalised (faithfulness already catches invented content); a
contradiction is. Version 1 of the judge prompt (verdicts without quoting) still made mistakes
(0 for an answer stating "25 working days"); quoting the evidence fixed those. One leniency
remains (comp-14 gets full marks without "up to 35%"); it only flatters the baseline.
It is also ~10x faster than Ragas correctness (one short call, thinking off).

The baseline's answers were **re-scored with the new method** (same answers, nothing re-run), and
that became the baseline: correctness 77.3 → 80.6; every other score unchanged. All comparisons
below use the new method on both sides. Ragas correctness is still available
(`eval_correctness_method = "ragas"`).

## 2. What went wrong in the baseline, and why

| Weakness | Cause found |
|---|---|
| Multi-step / comparison answers stop early ("London is higher" with no £60) | The **citation checker** removed every sentence with a worked-out number (£60, 28 days, £5,000) because that number is not written in the passage; the old prompt also never asked for the working |
| "2026 public holidays" answered with 2027 dates | The checker accepted "2026-01-01" because 2026 was in the question and "01" in the passage |
| "IT's budget for Q4 2026" answered from the Q3 report | Same: "Q4" and "2026" each appear somewhere, the prompt had no "exact match" rule |
| Follow-up "…meal allowance **there**?" listed every city | The rewrite prompt replaced pronouns but not place words, so "there" stayed in the search question |
| 6-years leave refused | The model wrote 26 (wrong) or the checker removed 28 (worked out) |
| "Which office has the most desks" refused | Re-ranker cut-off 0.05: table comparisons score 0.0085, so no passage reached the model |

## 3. Changes tried

### Citation checker (`app/generation/citations.py`, settings `citation_*`)
- **Worked-out numbers** (`citation_allow_arithmetic`): a number is supported if it is one +, -, ×,
  ÷ or ×n/100 step from numbers *written out* in the same sentence, earlier supported sentences or
  the question ("£180 is £60 more than £120"). A number that merely *can* be computed from the
  passage is still removed ("The difference is £60" alone), so the answer must show its working.
- **Years and quarters** (`citation_strict_periods`): "2026", "Q4 2026" must be in a cited passage
  itself (or its file/heading label), not only in the question.
- Words from the question and linking words ("total", "amounts to") count in the word check.

### Prompts
| Version | What changed | Size (system words) |
|---|---|---:|
| answer_v1 | baseline (Step 4) | 242 |
| answer_v2 | rules grouped; only the item asked; range rows; finish calculations/comparisons with numbers and result; exact year/quarter/place/item match or refuse; no "nearby facts" instead of an answer; 3 fictional examples; clearer refusal text | 632 |
| answer_v3 | v2's rules and examples in fewer words; passage count moved out of the system text so it is identical (cacheable) on every call | 440 |
| **answer_v4** (chosen) | v2's exact wording; only the passage count moved from the system text to the user message, so Ollama can reuse the processed system text | 632 |
| rewrite_v2 | also replaces "there", "that office", "then", "he/she" with what they refer to; 2 fictional examples | – |

Citation-checker fix found while testing DSPy (after full run 1): possessive names ("Manchester's")
were looked up with the "'s" and a correct sentence was removed. It now checks "Manchester".

A sharper range rule ("check the digits: £800 is in '£500.01 to £2,000'…") was tried for the
£5,000 approval question and made it *worse* (Finance Director again), so it was dropped.

### Focus runs (answers only; questions that were wrong or weak in the baseline)

| Run | Setup | Right answer/refuse call |
|---|---|---:|
| baseline (on these 17) | v1 prompts, old checker, cut-off 0.05 | 2 / 17 wrong calls + 13 weak answers |
| A | old prompts + new checker | 14 / 17 |
| B | answer_v2 + rewrite_v2 + new checker | 16 / 17 (calculations, £60 difference, Dublin follow-up, both missed refusals fixed) |
| C | B with **no cut-off** on all 40 should-refuse questions + 6 low-scoring answerable ones | 41 / 46 (model refused 35/40 by itself; the 5 misses all offered a "nearby fact") |
| D | B + "no nearby facts" rule + cut-off 0.005, 27 questions | 24 / 27 |

### promptfoo (`promptfooconfig.yaml`, `make promptfoo`)
11 fixed-passage tests, each also checked for JSON-safe output and no personal data:
citations survive the checker, £5,000 range row, £60 difference, 25+3=28, most/fewest, only the
city asked, refuse for 2026-vs-2027 and Q4-vs-Q3, refuse an unrelated question, don't repeat a
personal phone number, ignore an instruction hidden in a passage.

| Prompt | Passed |
|---|---:|
| answer_v1 | 7 / 11 (failed: range row, 28 days, 2026 vs 2027; one model timeout) |
| answer_v2 | 11 / 11 |

Final run, all four versions on the final code:

| Prompt | Passed | Failed |
|---|---:|---|
| answer_v1 | 8 / 11 | £5,000 range row, £60 difference (sentence without a marker), 2026 vs 2027 |
| answer_v2 | 11 / 11 | – |
| answer_v3 | 9 / 11 | £5,000 range row, most/fewest |
| **answer_v4** | **11 / 11** | – |

In the run before, v2 and v4 failed the 28-days test with a correct answer ("6 full years …
gets an additional 3 days"): the "2" of "every 2 full years" was only in the passage. The
checker now lets one number of a multiplication or division come straight from the cited
passage (`citation_arithmetic_passage_operand`); sums and differences still need both numbers
written out (otherwise "30 − 1" would explain a wrong "29 days"; a test keeps that removed).
Replaying the 150 stored replies of the last three full runs through the checker with and
without this rule changed none of them, so the final scorecard below is unaffected.

### Settings sweep (`eval/sweep.py`, `make sweep`; all 150 golden questions)
- **Chunk size: no effect on these documents.** 150, 250, 400, 600, 900 and 1,500 tokens all give
  the same 72 passages: every section is shorter than 150 tokens and tables are never split
  (largest passage 818 tokens). Kept at 400.
- **Candidates fetched (10–40) and passages kept (3–8):** recall@5 is 100 and MRR 99.5 for every
  combination once the cut-off is low; they only change prompt length. Kept 20 and 5.
- **Cut-off:** the deciding setting. At 0.05 the model got ~1.1 passages per question; 6 answerable
  questions got none (certain wrong refusals), while 31 of 40 should-refuse questions were refused
  "for free". The scores of answerable table comparisons (0.002–0.04) overlap with unanswerable
  questions, so no cut-off separates them. Errors (should-refuse answered + answerable left empty)
  from run C: 5 at 0–0.008, 6 at 0.01–0.02, 7 at 0.05. Chosen **0.005** together with the "no nearby
  facts" rule.

| Cut-off | Recall@5 | MRR | Answerable left with no passage | Should-refuse with no passage | Passages per question |
|---:|---:|---:|---:|---:|---:|
| 0.0 | 100 | 99.5 | 0 | 0 | 5 |
| 0.01 | 97.3 | 96.8 | 3 | 23 | 1.5 |
| 0.02 | 96.4 | 95.9 | 4 | 27 | 1.3 |
| 0.05 (old) | 94.1 | 94.1 | 6 | 31 | 1.1 |
| 0.1 | 90.5 | 90.5 | 10 | 34 | 1.0 |

- **Temperature:** kept at 0 (answers must be repeatable for the citation check and the gate).

### DSPy (`eval/dspy_optimize.py`, `make dspy`)
Training split = the 100 golden questions not in the quick set (40 used); held out = the 50 quick
questions. The program answers with answer_v2's rules as instructions; BootstrapFewShot keeps up
to 3 training answers that pass a fast metric (citation checker + key numbers/names present) as
worked examples. DSPy talks to Ollama through its own engine (`ollama/` profile; the `openai/`
profile sends `max_completion_tokens`, which Ollama ignores, and one reply ran past 1,500 tokens).

| Program | Held-out score (fast metric) | Time for 50 answers |
|---|---:|---:|
| plain (answer_v2 rules) | 86.1 | 381 s |
| optimised (3 examples: carry-over days, doctor's note, sick-call time) | 90.2 | 528 s (+39%) |

**Not adopted.** Each example carries its full passages (~1,350 extra tokens per call, hence +39%
time); the examples are real HR leave-policy passages, so putting them in every prompt would show
HR content to staff who may not read that document (a permission leak); and the gain is on a proxy
metric in DSPy's own prompt format, not on the app's answers. What the examples teach (short full
sentences, each with its marker) is already in v2's rules.

## 4. Full runs (50 quick questions, judged)

| Run | Setup | Gate | Correct | Faithful | Refuse right | Citations right | Median s | p95 s |
|---|---|---|---:|---:|---:|---:|---:|---:|
| baseline | answer_v1, rewrite_v1, cut-off 0.05, old checker (re-scored) | – | 80.6 | 90.5 | 92 | 97.4 | 5.77 | 17.33 |
| 1 | answer_v2, rewrite_v2, cut-off 0.005, new checker | PASS | 91.0 | 95.7 | 100 | 97.6 | 11.73 | 22.60 |
| 2 | answer_v3 (shorter) | **FAIL** (citations −2.2) | 86.0 | 95.8 | 98 | 95.2 | 7.69 | 19.13 |
| 3 | = run 1 again on the final code (possessive fix) | PASS | 91.0 | 95.7 | 100 | 97.6 | 11.57 | 18.90 |
| **4** | **answer_v4** (chosen) | **PASS** | **88.7** | **95.7** | **100** | **97.6** | **7.92** | **21.49** |

Run 3 reproduced run 1 answer for answer (temperature 0). Run 4: all 50 questions were answered
with v4; 42 answers were identical to run 3's (same passages), so their judge scores were reused,
and the 8 that differ were judged (`eval/reports/20261212_230022_answer-v4_quick/meta.json`).
Recall, MRR, faithfulness, citations and refusals are the same as v2; correctness is 2.3 lower
(fact-35 leaves out the 4-hour resolution target, comp-08 the laptop names).

**Speed, measured fairly.** Full runs were hours apart with very different memory pressure on this
16 GB Mac (swap at 10-16 GB), so the old setup was timed again on the same 50 questions right
before v4: median 7.43 s, p95 16.22 s, first word 2.46 s. Against that: v2 11.57 s (+56%), v4
7.92 s (+7%). v2's longer prompt is read from scratch on every call; v4's identical system text
is reused, so its first word comes after 3.97 s instead of 6.24 s.

## 5. Chosen version

**answer_v4 + rewrite_v2 + cut-off 0.005 + the Step 9 citation checker** (key-points judging).
It keeps almost all of v2's gain at about the old speed; v2 is 2.3 points more correct but about
50% slower, which breaks the "not much slower" rule. Against the baseline every metric is at
least as good:

| Score | Before | After |
|---|---:|---:|
| Search finds the right document | 95.9 | 100 |
| Right document near the top | 95.9 | 98.6 |
| Answers stick to the passages | 90.5 | 95.7 |
| Answers are correct | 80.6 | 88.7 |
| Citations point to the right document | 97.4 | 97.6 |
| Refuses exactly when it should | 92 | 100 |
| Median / p95 seconds (same conditions) | 7.43 / 16.22 | 7.92 / 21.49 |

| Question type | Correct before → after | Refusals right before → after |
|---|---|---|
| Factual | 91.0 → 91.0 | 100 → 100 |
| Table lookup | 86.7 → 86.7 | 100 → 100 |
| Multi-step | 64.3 → 85.7 | 85.7 → 100 |
| Comparison | 69.0 → 90.5 | 85.7 → 100 |
| Not in documents | – | 80 → 100 |
| Permission | – | 100 → 100 |

Still weak: the £5,000 approval row (the model reads the £10,000.01-£50,000 row; flaky, a sharper
rule made it worse), and "most/latest" questions whose passage scores below 0.005 (comp-09,
comp-19 in the full set). Ideas for later: a table-aware re-ranking boost, or the 14B model on a
bigger server (Step 10).
