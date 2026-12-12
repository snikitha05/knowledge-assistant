"""The scorecard: plain text for the terminal, Markdown and an HTML page for each run."""

import html

LABELS: dict[str, tuple[str, str]] = {
    "recall_at_k": ("Search finds the right document",
                    "recall@{k}: share of expected documents among the first {k} passages found"),
    "mrr": ("Right document near the top",
            "MRR: 100 = always the first passage, 50 = usually the second"),
    "faithfulness": ("Answers stick to the passages",
                     "Ragas faithfulness: share of claims backed by the passages given"),
    "answer_correctness": ("Answers are correct",
                           "Ragas answer correctness against the expected answer "
                           "(a wrong refusal counts as 0)"),
    "citation_accuracy": ("Citations point to the right document",
                          "share of [S#] citations from an expected source document"),
    "cited_answers": ("Answers carry citations", "share of given answers with at least one [S#]"),
    "refusal_accuracy": ("Refuses exactly when it should",
                         "share of all questions where answer/refuse was the right call"),
    "correct_refusals": ("Says 'not found' when it should",
                         "of the unanswerable and permission questions: share refused"),
    "answered_rate": ("Answers what it can",
                      "of the answerable questions: share answered (not refused)"),
}  # fmt: skip
TYPE_NAMES = {"factual": "Factual", "table": "Table lookup", "multi_step": "Multi-step",
              "comparison": "Comparison", "unanswerable": "Not in documents",
              "permission": "Permission"}  # fmt: skip


def fmt(v, unit: str = "") -> str:
    if v is None:
        return "–"
    return f"{v:g}{unit}" if isinstance(v, int | float) else str(v)


def change_text(c: dict | None) -> str:
    if not c:
        return ""
    d = c["change"]
    return "±0" if d == 0 else f"{d:+g}"


def metric_rows(results: dict) -> list[tuple[str, str, str, str, str, str]]:
    """(key, label, score, baseline, change, description) for every quality metric."""
    s, gate = results["summary"], results["gate"]
    rows = []
    for key, (label, desc) in LABELS.items():
        c = gate["changes"].get(key)
        rows.append((key, label, fmt(s["metrics"].get(key)), fmt(c["baseline"]) if c else "",
                     change_text(c), desc.format(k=s["k"])))  # fmt: skip
    return rows


def speed_cost_lines(results: dict) -> list[str]:
    sp, co = results["summary"]["speed"], results["summary"]["cost"]
    cur = results["setup"]["currency"]
    money = (f"{cur}{co['money_total']:g} in total ({cur}{co['money_per_question']:g} per question)"
             if co["money_total"] else
             f"{cur}0: the model runs locally (set a price per million tokens in the "
             "settings to compare with a paid service)")  # fmt: skip
    return [
        f"Time per answer: median {fmt(sp['median_seconds'])} s, slowest 5% over "
        f"{fmt(sp['p95_seconds'])} s; first word after {fmt(sp['first_word_median_seconds'])} s "
        f"(median); whole run {fmt(sp['total_minutes'])} min",
        f"Tokens: {co['tokens_in']:,} in + {co['tokens_out']:,} out "
        f"(about {co['tokens_per_question']:,} per question)",
        f"Cost: {money}",
    ]


def count_line(results: dict) -> str:
    c = results["summary"]["counts"]
    leaks = results["summary"]["permission_leaks"]
    return (f"{c['refused']} refused ({c['wrong_refusals']} wrongly), "
            f"{c['missed_refusals']} answered when they should have refused, "
            f"{c['blocked_by_input_guard']} stopped by the input checks, "
            f"{len(leaks)} permission leaks, {c['errors']} errors, "
            f"{c['judge_failures']} judge failures")  # fmt: skip


def verdict(results: dict) -> str:
    return "PASS" if results["gate"]["passed"] else "FAIL"


def terminal(results: dict) -> str:
    s, gate, setup = results["summary"], results["gate"], results["setup"]
    out = ["", "=" * 96,
           f"EVALUATION SCORECARD: {verdict(results)}    ({s['questions']} questions, "
           f"subset '{results['subset']}', run {results['run']})", "=" * 96]  # fmt: skip
    base = f"vs {gate['baseline_run']}" if gate.get("baseline_run") else ""
    out.append(f"{'':38}{'score':>7}{'baseline':>10}{'change':>8}   {base}")
    for _, label, score, b, ch, _ in metric_rows(results):
        out.append(f"{label:38}{score:>7}{b:>10}{ch:>8}")
    out += ["", count_line(results), *speed_cost_lines(results), "", "By question type:"]
    out.append(f"  {'type':20}{'n':>4}{'recall':>8}{'MRR':>6}{'faith':>7}{'correct':>9}"
               f"{'refusal':>9}")  # fmt: skip
    for t, v in s["by_type"].items():
        out.append(f"  {TYPE_NAMES.get(t, t):20}{v['n']:>4}{fmt(v['recall_at_k']):>8}"
                   f"{fmt(v['mrr']):>6}{fmt(v['faithfulness']):>7}"
                   f"{fmt(v['answer_correctness']):>9}{fmt(v['refusal_accuracy']):>9}")  # fmt: skip
    if gate["failures"]:
        out += ["", "Why it FAILED:"] + [f"  - {f}" for f in gate["failures"]]
    out += [f"Note: {n}" for n in gate["notes"]]
    out += ["", f"Model {setup['llm_model']}, prompt {setup['answer_prompt']}, judge "
            f"{setup['judge_model']}", ""]  # fmt: skip
    return "\n".join(out)


def markdown(results: dict) -> str:
    s, gate, setup = results["summary"], results["gate"], results["setup"]
    md = [f"# Evaluation scorecard: **{verdict(results)}**", "",
          f"Run `{results['run']}` · subset `{results['subset']}` ({s['questions']} questions) · "
          f"{results['created']}", "",
          f"Model `{setup['llm_model']}`, prompt `{setup['answer_prompt']}`, judge "
          f"`{setup['judge_model']}`, k = {s['k']}"]  # fmt: skip
    if gate.get("baseline_run"):
        md.append(f"Compared with baseline `{gate['baseline_run']}`.")
    if gate["failures"]:
        md += ["", "## Why it failed"] + [f"- {f}" for f in gate["failures"]]
    if gate["notes"]:
        md += [""] + [f"> {n}" for n in gate["notes"]]
    md += [
        "",
        "## Scores (0–100, higher is better)",
        "",
        "| Metric | Score | Baseline | Change | What it means |",
        "|---|---:|---:|---:|---|",
    ]
    for _, label, score, b, ch, desc in metric_rows(results):
        md.append(f"| {label} | {score} | {b} | {ch} | {desc} |")
    md += ["", count_line(results) + ".", "", "## Speed and cost", ""]
    md += [f"- {line}" for line in speed_cost_lines(results)]
    md += ["", "## By question type", "",
           "| Type | Questions | Recall | MRR | Faithfulness | Correctness | Refusal accuracy |",
           "|---|---:|---:|---:|---:|---:|---:|"]  # fmt: skip
    for t, v in s["by_type"].items():
        md.append(f"| {TYPE_NAMES.get(t, t)} | {v['n']} | {fmt(v['recall_at_k'])} | "
                  f"{fmt(v['mrr'])} | {fmt(v['faithfulness'])} | "
                  f"{fmt(v['answer_correctness'])} | {fmt(v['refusal_accuracy'])} |")  # fmt: skip
    if s["worst"]:
        md += ["", "## Weakest answers", "", "| Id | Question | Problem |", "|---|---|---|"]
        for w in s["worst"]:
            q = w["question"].replace("|", "/")
            md.append(f"| {w['id']} ({w['user']}) | {q} | {w['problem']} |")
    return "\n".join(md) + "\n"


CSS = """
body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;max-width:64rem;margin:2rem auto;
padding:0 1rem;color:#1d2433;line-height:1.45}
h1{margin-bottom:.2rem} .muted{color:#5b6475} .verdict{display:inline-block;padding:.2rem .8rem;
border-radius:.4rem;color:#fff;font-weight:700} .PASS{background:#1f7a3f} .FAIL{background:#b42318}
table{border-collapse:collapse;width:100%;margin:.6rem 0 1.4rem}
th,td{border-bottom:1px solid #e3e6ec;
padding:.45rem .6rem;text-align:left;vertical-align:top} td.n,th.n{text-align:right;
font-variant-numeric:tabular-nums} .up{color:#1f7a3f} .down{color:#b42318} .box{background:#fdf1f0;
border-left:4px solid #b42318;padding:.6rem 1rem} .note{background:#f3f5f9;padding:.6rem 1rem}
"""


def page(results: dict) -> str:
    s, gate, setup = results["summary"], results["gate"], results["setup"]
    e = html.escape
    v = verdict(results)
    h = [f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>Scorecard {v} · "
         f"{e(results['run'])}</title><style>{CSS}</style></head><body>",
         f"<h1>Evaluation scorecard <span class='verdict {v}'>{v}</span></h1>",
         f"<p class='muted'>Run {e(results['run'])} · {s['questions']} questions (subset "
         f"'{e(results['subset'])}') · {e(results['created'])}<br>Model {e(setup['llm_model'])}, "
         f"prompt {e(setup['answer_prompt'])}, judge {e(setup['judge_model'])}"
         + (f" · compared with baseline {e(gate['baseline_run'])}" if gate.get("baseline_run")
            else "") + "</p>"]  # fmt: skip
    if gate["failures"]:
        h.append(
            "<div class='box'><b>Why it failed</b><ul>"
            + "".join(f"<li>{e(f)}</li>" for f in gate["failures"])
            + "</ul></div>"
        )
    for n in gate["notes"]:
        h.append(f"<p class='note'>{e(n)}</p>")
    h.append("<h2>Scores <span class='muted'>(0–100, higher is better)</span></h2><table><tr>"
             "<th>Metric</th><th class='n'>Score</th><th class='n'>Baseline</th>"
             "<th class='n'>Change</th><th>What it means</th></tr>")  # fmt: skip
    for _, label, score, b, ch, desc in metric_rows(results):
        cls = "up" if ch.startswith("+") else "down" if ch.startswith("-") else ""
        h.append(
            f"<tr><td>{e(label)}</td><td class='n'><b>{score}</b></td><td class='n'>{b}</td>"
            f"<td class='n {cls}'>{ch}</td><td class='muted'>{e(desc)}</td></tr>"
        )
    h.append(
        f"</table><p>{e(count_line(results))}.</p><h2>Speed and cost</h2><ul>"
        + "".join(f"<li>{e(x)}</li>" for x in speed_cost_lines(results))
        + "</ul>"
    )
    h.append(
        "<h2>By question type</h2><table><tr><th>Type</th><th class='n'>Questions</th>"
        "<th class='n'>Recall</th><th class='n'>MRR</th><th class='n'>Faithfulness</th>"
        "<th class='n'>Correctness</th><th class='n'>Refusal accuracy</th></tr>"
    )
    for t, x in s["by_type"].items():
        h.append(f"<tr><td>{e(TYPE_NAMES.get(t, t))}</td><td class='n'>{x['n']}</td>"
                 + "".join(f"<td class='n'>{fmt(x[m])}</td>" for m in
                           ("recall_at_k", "mrr", "faithfulness", "answer_correctness",
                            "refusal_accuracy")) + "</tr>")  # fmt: skip
    h.append("</table>")
    if s["worst"]:
        h.append(
            "<h2>Weakest answers</h2><table><tr><th>Question</th><th>Problem</th>"
            "<th>Answer given</th><th>Expected</th></tr>"
        )
        for w in s["worst"]:
            h.append(
                f"<tr><td><b>{e(w['id'])}</b> ({e(w['user'])})<br>{e(w['question'])}</td>"
                f"<td>{e(w['problem'])}</td><td class='muted'>{e(w['answer'])}</td>"
                f"<td class='muted'>{e(w['expected'])}</td></tr>"
            )
        h.append("</table>")
    h.append("</body></html>")
    return "\n".join(h)
