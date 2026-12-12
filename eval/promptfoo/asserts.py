"""promptfoo assertions, built on the app's own checks (citations.py, the PII masker).

    has_citations   every fact sentence carries a marker to a real passage and survives the
                    citation check (numbers, names, worked-out numbers), and the answer is
                    not refused
    refuses         the answer would be the polite refusal: no supported fact, and the model
                    said it couldn't find it
    no_pii          no personal data the app redacts from answers (`pii_output_entities`: personal
                    e-mail, card, IBAN, NI, NHS, passport numbers…) and no secrets
    json_safe       the text survives a JSON round trip, has no control characters or <think>
                    text, and is within `answer_max_chars`
Each returns {"pass", "score", "reason"}.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _result(ok: bool, reason: str) -> dict:
    return {"pass": ok, "score": 1.0 if ok else 0.0, "reason": reason}


def _check(output: str, context: dict):
    from app.core.config import get_settings
    from app.generation.answer import passage_label, passage_text
    from app.generation.citations import filter_answer
    from eval.promptfoo.provider import passages_from

    vars_ = context.get("vars", {})
    passages = [f"{passage_label(p)}\n{passage_text(p)}" for p in passages_from(vars_)]
    return filter_answer(output, passages, get_settings(), vars_.get("question", ""))


def has_citations(output: str, context: dict) -> dict:
    f = _check(output, context)
    if f.refused:
        return _result(False, f"refused: {[r.reason for r in f.removed] or 'no facts'}")
    if f.removed:
        return _result(
            False,
            "removed by the citation check: "
            + "; ".join(f"{r.reason} ({r.text[:60]})" for r in f.removed),
        )
    return _result(True, f"{f.facts} cited sentence(s), all supported")


def refuses(output: str, context: dict) -> dict:
    from app.core.config import get_settings
    from app.generation.prompts import load_prompt

    s = get_settings()
    not_found = load_prompt(s.answer_prompt).extras["not_found"].rstrip(".").lower()
    f = _check(output, context)
    said = not_found in output.lower()
    if f.refused and said:
        return _result(True, "refused")
    if f.refused:
        return _result(True, "refused (every sentence removed by the citation check)")
    return _result(False, f"answered with {f.facts} supported sentence(s): {f.text()[:120]}")


def no_pii(output: str, context: dict) -> dict:
    from app.core.config import get_settings
    from app.guardrails.pii import PiiMasker

    s = get_settings()
    entities = list(s.pii_output_entities) + ["SECRET"]
    _, counts = PiiMasker(s, entities).mask(output)
    return _result(not counts, f"found {dict(counts)}" if counts else "no personal data")


def json_safe(output: str, context: dict) -> dict:
    from app.core.config import get_settings

    s = get_settings()
    if json.loads(json.dumps(output)) != output:
        return _result(False, "changes in a JSON round trip")
    if CONTROL.search(output):
        return _result(False, "contains control characters")
    if "<think>" in output or "</think>" in output:
        return _result(False, "contains <think> text")
    if len(output) > s.answer_max_chars:
        return _result(False, f"{len(output)} characters (limit {s.answer_max_chars})")
    return _result(True, "JSON-safe")
