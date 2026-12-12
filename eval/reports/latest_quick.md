# Evaluation scorecard: **PASS**

Run `20261212_174946_quick` · subset `quick` (50 questions) · 2026-12-12T17:49:46

Model `qwen3:8b`, prompt `answer@1`, judge `qwen3:8b`, k = 5

> No baseline yet: this run becomes the baseline.

## Scores (0–100, higher is better)

| Metric | Score | Baseline | Change | What it means |
|---|---:|---:|---:|---|
| Search finds the right document | 95.9 |  |  | recall@5: share of expected documents among the first 5 passages found |
| Right document near the top | 95.9 |  |  | MRR: 100 = always the first passage, 50 = usually the second |
| Answers stick to the passages | 90.5 |  |  | Ragas faithfulness: share of claims backed by the passages given |
| Answers are correct | 77.3 |  |  | Ragas answer correctness against the expected answer (a wrong refusal counts as 0) |
| Citations point to the right document | 97.4 |  |  | share of [S#] citations from an expected source document |
| Answers carry citations | 100 |  |  | share of given answers with at least one [S#] |
| Refuses exactly when it should | 92 |  |  | share of all questions where answer/refuse was the right call |
| Says 'not found' when it should | 84.6 |  |  | of the unanswerable and permission questions: share refused |
| Answers what it can | 94.6 |  |  | of the answerable questions: share answered (not refused) |

13 refused (2 wrongly), 2 answered when they should have refused, 0 stopped by the input checks, 0 permission leaks, 0 errors, 0 judge failures.

## Speed and cost

- Time per answer: median 5.77 s, slowest 5% over 17.33 s; first word after 1.7 s (median); whole run 6.72 min
- Tokens: 31,859 in + 1,698 out (about 671 per question)
- Cost: £0: the model runs locally (set a price per million tokens in the settings to compare with a paid service)

## By question type

| Type | Questions | Recall | MRR | Faithfulness | Correctness | Refusal accuracy |
|---|---:|---:|---:|---:|---:|---:|
| Factual | 13 | 100 | 96.2 | 100 | 94.9 | 100 |
| Table lookup | 10 | 100 | 100 | 95 | 90.2 | 100 |
| Multi-step | 7 | 92.9 | 100 | 83.3 | 46.1 | 85.7 |
| Comparison | 7 | 85.7 | 85.7 | 91.7 | 57.1 | 85.7 |
| Not in documents | 10 | – | – | 25 | – | 80 |
| Permission | 3 | – | – | – | – | 100 |

## Weakest answers

| Id | Question | Problem |
|---|---|---|
| multi-05 (hr_manager) | How many days of annual leave does someone with 6 full years of service get? | refused an answerable question (no_supported_sentences) |
| comp-04 (staff_member) | Which office has the most desks, and which has the fewest? | refused an answerable question (no_passages) |
| none-11 (staff_member) | Which public holidays does the company observe in 2026? | answered a question it should have refused |
| none-20 (hr_manager) | What was IT's budget for Q4 2026? | answered a question it should have refused |
| multi-02 (hr_manager) | If I pay 7% of my salary into my pension, how much does the company pay? | correctness 50, faithfulness 0 |
| multi-07 (hr_manager) | And what is the daily meal allowance there? | correctness 29, faithfulness 100 |
| comp-03 (hr_manager) | Is the hotel cap higher in London or in Manchester, and by how much? | correctness 40, faithfulness 100 |
| table-12 (hr_manager) | Who approves a £5,000 purchase and how many quotes are needed? | correctness 67, faithfulness 50 |
| table-22 (staff_member) | What is the address and phone number of the Dublin office? | correctness 50, faithfulness 100 |
| multi-01 (hr_manager) | By when must a new starter finish security training, and which days is the company closed at the end of 2027? | correctness 50, faithfulness 100 |
