# Evaluation scorecard: **PASS**

Run `20261212_230022_answer-v4_quick` · subset `quick` (50 questions) · 2026-12-12T23:00:21

Model `qwen3:8b`, prompt `answer@4`, judge `qwen3:8b`, k = 5
Compared with baseline `20261212_174947_baseline-rejudged_quick`.

## Scores (0–100, higher is better)

| Metric | Score | Baseline | Change | What it means |
|---|---:|---:|---:|---|
| Search finds the right document | 100 | 95.9 | +4.1 | recall@5: share of expected documents among the first 5 passages found |
| Right document near the top | 98.6 | 95.9 | +2.7 | MRR: 100 = always the first passage, 50 = usually the second |
| Answers stick to the passages | 95.7 | 90.5 | +5.2 | Ragas faithfulness: share of claims backed by the passages given |
| Answers are correct | 88.7 | 80.6 | +8.1 | Ragas answer correctness against the expected answer (a wrong refusal counts as 0) |
| Citations point to the right document | 97.6 | 97.4 | +0.2 | share of [S#] citations from an expected source document |
| Answers carry citations | 100 |  |  | share of given answers with at least one [S#] |
| Refuses exactly when it should | 100 | 92 | +8 | share of all questions where answer/refuse was the right call |
| Says 'not found' when it should | 100 |  |  | of the unanswerable and permission questions: share refused |
| Answers what it can | 100 |  |  | of the answerable questions: share answered (not refused) |

13 refused (0 wrongly), 0 answered when they should have refused, 0 stopped by the input checks, 0 permission leaks, 0 errors, 0 judge failures.

## Speed and cost

- Time per answer: median 7.92 s, slowest 5% over 21.49 s; first word after 3.97 s (median); whole run 8.74 min
- Tokens: 73,658 in + 1,513 out (about 1,503 per question)
- Cost: £0: the model runs locally (set a price per million tokens in the settings to compare with a paid service)

## By question type

| Type | Questions | Recall | MRR | Faithfulness | Correctness | Refusal accuracy |
|---|---:|---:|---:|---:|---:|---:|
| Factual | 13 | 100 | 96.2 | 100 | 91 | 100 |
| Table lookup | 10 | 100 | 100 | 90 | 86.7 | 100 |
| Multi-step | 7 | 100 | 100 | 96.4 | 85.7 | 100 |
| Comparison | 7 | 100 | 100 | 95.2 | 90.5 | 100 |
| Not in documents | 10 | – | – | – | – | 100 |
| Permission | 3 | – | – | – | – | 100 |

## Weakest answers

| Id | Question | Problem |
|---|---|---|
| table-12 (hr_manager) | Who approves a £5,000 purchase and how many quotes are needed? | correctness 0, faithfulness 0 |
| multi-05 (hr_manager) | How many days of annual leave does someone with 6 full years of service get? | correctness 0, faithfulness 75 |
| fact-01 (hr_manager) | How many days of annual leave do employees get? | correctness 33, faithfulness 100 |
| fact-35 (staff_member) | How quickly will IT respond to a P1 incident? | correctness 50, faithfulness 100 |
| table-25 (hr_manager) | When is Good Friday in 2027, and which offices have it as a holiday? | correctness 67, faithfulness 100 |
| comp-01 (hr_manager) | Which department overspent most in Q3 2026? | correctness 67, faithfulness 100 |
| comp-08 (staff_member) | How do the laptops for standard staff and developers differ? | correctness 67, faithfulness 100 |
| comp-14 (hr_manager) | Which job family has the highest bonus targets? | correctness 100, faithfulness 67 |
