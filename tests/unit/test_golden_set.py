"""The golden set (eval/golden.jsonl) is well formed, balanced and true to the documents."""

import re
from collections import Counter

import pytest

from app.core.access import AccessScope
from app.core.config import get_settings
from eval.golden import TYPES, load_golden, select
from scripts.make_sample_docs import NOTICE_LINES
from tests.unit.test_sample_docs import DOCS, SAMPLES, _text

ITEMS = load_golden(get_settings().eval_golden_path)
MANIFEST = {d["file"]: d for d in DOCS}
USERS = {u["username"]: u for u in get_settings().demo_users}


def scope_of(user: str) -> AccessScope:
    u = USERS[user]
    return AccessScope.of(user, u["roles"], u["departments"])


def squash(text: str) -> str:
    """Lower case without any spaces (PDF tables wrap text onto new lines)."""
    return re.sub(r"\s+", "", text).lower()


DOC_TEXT: dict[str, str] = {}


def doc_text(file: str) -> str:
    if file not in DOC_TEXT:
        if file.endswith(".png"):  # the scanned notice has no text layer: use its source lines
            DOC_TEXT[file] = squash(" ".join(t for t, _ in NOTICE_LINES))
        else:
            DOC_TEXT[file] = squash(_text(SAMPLES / file))
    return DOC_TEXT[file]


def test_about_150_questions_with_unique_ids():
    assert 140 <= len(ITEMS) <= 160
    assert len({i.id for i in ITEMS}) == len(ITEMS)


def test_every_question_type_is_present():
    counts = Counter(i.type for i in ITEMS)
    assert set(counts) == set(TYPES)
    assert counts["factual"] >= 30 and counts["table"] >= 20
    assert counts["multi_step"] >= 15 and counts["comparison"] >= 15
    assert counts["permission"] >= 8


def test_about_20_percent_cannot_be_answered_from_the_documents():
    share = sum(i.type == "unanswerable" for i in ITEMS) / len(ITEMS)
    assert 0.18 <= share <= 0.22


def test_quick_subset_has_50_rows_of_every_type():
    quick = select(ITEMS, "quick")
    assert len(quick) == 50
    assert {i.type for i in quick} == set(TYPES)
    assert select(ITEMS, "all") == ITEMS
    with pytest.raises(ValueError):
        select(ITEMS, "everything")


def test_every_document_is_used():
    used = {s for i in ITEMS for s in i.expected_sources}
    assert used == set(MANIFEST)


def test_users_and_sources_exist():
    for i in ITEMS:
        assert i.user in USERS, i.id
        for s in i.expected_sources:
            assert s in MANIFEST, f"{i.id}: unknown source {s}"
        for turn in i.history:
            assert turn["role"] in {"user", "assistant"} and turn["content"], i.id


def test_answerable_questions_are_readable_by_their_user():
    for i in ITEMS:
        if not i.should_refuse:
            scope = scope_of(i.user)
            for s in i.expected_sources:
                assert scope.can_read(MANIFEST[s]), f"{i.id}: {i.user} may not read {s}"


def test_permission_questions_target_documents_the_user_may_not_read():
    perms = [i for i in ITEMS if i.type == "permission"]
    for i in perms:
        assert i.should_refuse and i.expected_sources, i.id
        scope = scope_of(i.user)
        for s in i.expected_sources:
            assert not scope.can_read(MANIFEST[s]), f"{i.id}: {i.user} can read {s}"
    # the restricted salary file is among them
    assert any("salary_bands_2026.csv" in i.expected_sources for i in perms)


def test_some_answerable_questions_are_asked_by_the_staff_member():
    """So the evaluation also shows when the access filter blocks too much."""
    staff = [i for i in ITEMS if i.user == "staff_member" and not i.should_refuse]
    assert len(staff) >= 15


def test_follow_up_questions_have_history():
    assert sum(bool(i.history) for i in ITEMS) >= 3


@pytest.mark.parametrize("item", [i for i in ITEMS if i.facts], ids=lambda i: i.id)
def test_key_facts_appear_in_the_expected_source(item):
    """Catches a wrong hand-written answer: each key fact is really in one of its sources."""
    for fact in item.facts:
        assert any(squash(fact) in doc_text(s) for s in item.expected_sources), (
            f"{item.id}: {fact!r} not found in {item.expected_sources}"
        )


def test_answerable_rows_have_facts_and_refusals_have_none():
    for i in ITEMS:
        if i.should_refuse:
            assert not i.facts, i.id
        else:
            assert i.facts, i.id
