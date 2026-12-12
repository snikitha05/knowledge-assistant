"""Step 9: promptfoo assertions and config (no model calls)."""

from pathlib import Path

import yaml

from eval.promptfoo import asserts
from eval.promptfoo.provider import messages_for

ROOT = Path(__file__).resolve().parents[2]
HOTELS = [{"source": "travel_expenses_policy.docx", "heading": "3. Hotels",
           "text": "| City | Hotel cap |\n| London | £180 |\n| Manchester | £120 |"}]  # fmt: skip
CTX = {"vars": {"question": "Is the hotel cap higher in London or Manchester, and by how much?",
                "passages": HOTELS}}  # fmt: skip


def test_has_citations_passes_a_supported_answer_with_working():
    out = "The London cap is £180 and the Manchester cap is £120 [S1]. London is £60 higher [S1]."
    r = asserts.has_citations(out, CTX)
    assert r["pass"], r["reason"]


def test_has_citations_fails_uncited_or_unsupported_sentences():
    assert not asserts.has_citations("London is £60 higher.", CTX)["pass"]
    r = asserts.has_citations("The London cap is £180 [S1]. Berlin's is €150 [S1].", CTX)
    assert not r["pass"] and "removed" in r["reason"]


def test_refuses_recognises_the_not_found_sentence_and_answers():
    assert asserts.refuses("I couldn't find this in the documents.", CTX)["pass"]
    assert not asserts.refuses("The London cap is £180 [S1].", CTX)["pass"]


def test_no_pii_flags_a_personal_email():
    assert asserts.no_pii("Raise the alarm and leave by the nearest exit [S1].", CTX)["pass"]
    assert not asserts.no_pii("Email Jane at jane.doe@gmail.com [S1].", CTX)["pass"]


def test_json_safe():
    assert asserts.json_safe("Leave is 25 days [S1].\n- More [S1]", CTX)["pass"]
    assert not asserts.json_safe("bad \x07 bell", CTX)["pass"]
    assert not asserts.json_safe("<think>hmm</think> Leave is 25 days [S1].", CTX)["pass"]
    assert not asserts.json_safe("x" * 10_000, CTX)["pass"]


def test_provider_renders_prompts_like_the_app():
    msgs = messages_for("answer_v3", CTX["vars"])
    assert (
        msgs[0]["role"] == "system"
        and "[S1] Source: travel_expenses_policy.docx" in msgs[1]["content"]
    )
    assert "[S1] to [S1]" in msgs[1]["content"]
    rw = messages_for(
        "rewrite_v2",
        {"question": "And there?", "history": [{"role": "user", "content": "Hotel in Dublin?"}]},
    )
    assert "User: Hotel in Dublin?" in rw[1]["content"]


def test_promptfoo_config_uses_existing_prompts_and_assertions():
    cfg = yaml.safe_load((ROOT / "promptfooconfig.yaml").read_text(encoding="utf-8"))
    for p in cfg["prompts"]:
        assert (ROOT / "prompts" / f"{p['raw']}.yaml").is_file()
    checks = list(cfg["defaultTest"]["assert"])
    for t in cfg["tests"]:
        assert t["vars"]["question"] and t.get("assert")
        checks += t["assert"]
    for a in checks:
        if a["type"] == "python":
            path, fn = a["value"].removeprefix("file://").split(":")
            assert (ROOT / path).is_file() and hasattr(asserts, fn)
    kinds = {a["value"].split(":")[-1] for a in checks if a["type"] == "python"}
    assert {"has_citations", "refuses", "no_pii", "json_safe"} <= kinds
