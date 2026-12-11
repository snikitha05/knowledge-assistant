"""Step 4 citation checker: markers, sentence splitting (whole and streamed), support checks."""

import pytest

from app.core.config import Settings
from app.generation.citations import (
    CitationFilter,
    Segment,
    SentenceSplitter,
    check_sentence,
    cited_numbers,
    filter_answer,
    is_not_found,
    split_sentences,
    strip_citations,
)

S = Settings(_env_file=None)
PASSAGES = [
    "5. Parental leave\nThe primary carer gets 16 weeks of parental leave at full pay, then "
    "23 weeks at statutory pay.",
    "3. Hotels\nThe maximum hotel cost per night in London is £180 and elsewhere in the UK £120.",
    "Key contacts\nHead of IT: Daniel Reyes, daniel.reyes@northwind-demo.example, ext. 4300.",
    "2. Approval limits\n| £10,000.01 to £50,000 | Finance Director | 3 written quotes |",
]


def texts(segments):
    return [s.text for s in segments]


# ---------- markers ----------


@pytest.mark.parametrize(
    "text, nums",
    [
        ("Leave is 16 weeks [S1].", [1]),
        ("Hotels cost £180 [S2][S1].", [2, 1]),
        ("Both [S1, S3] and [S1;S2].", [1, 3, 2]),
        ("Lower case [s2] and spaced [ S 3 ].", [2, 3]),
        ("Short form [S1, 3].", [1, 3]),
        ("No markers [1] or (S1) here.", []),
    ],
)
def test_cited_numbers(text, nums):
    assert cited_numbers(text) == nums


def test_strip_citations_tidies_spaces():
    assert strip_citations("Leave is 16 weeks [S1] .") == "Leave is 16 weeks."
    assert strip_citations("A [S1][S2], then B [S3].") == "A, then B."


# ---------- splitting into sentences ----------


def test_split_keeps_markers_with_their_sentence():
    segs = split_sentences("Leave is 16 weeks [S1]. Hotels cost £180. [S2] Done [S3].")
    assert texts(segs) == ["Leave is 16 weeks [S1].", "Hotels cost £180. [S2]", "Done [S3]."]


def test_split_ignores_abbreviations_decimals_and_addresses():
    text = ("Call ext. 4300 e.g. for help [S3]. It costs £10,000.01 or more [S4]. "
            "Use vpn.northwind-demo.example today [S1].")  # fmt: skip
    assert len(split_sentences(text)) == 3


def test_split_bullets_and_new_lines():
    segs = split_sentences("The limits are:\n- London: £180 [S2]\n- Elsewhere: £120 [S2]\n")
    assert texts(segs) == ["The limits are:", "- London: £180 [S2]", "- Elsewhere: £120 [S2]"]
    assert [s.new_line for s in segs] == [True, True, True]


def test_sentences_on_one_line_are_not_new_lines():
    segs = split_sentences("A is 1 [S1]. B is 2 [S1].")
    assert [s.new_line for s in segs] == [True, False]


@pytest.mark.parametrize("size", [1, 2, 3, 7])
def test_streamed_split_matches_whole_split(size):
    text = ("The primary carer gets 16 weeks [S1]. Then 23 weeks at statutory pay. [S1] "
            "Hotels:\n- London £180 [S2]\n- UK £120 [S2]\nCall ext. 4300 [S3].")  # fmt: skip
    sp = SentenceSplitter()
    out = []
    for i in range(0, len(text), size):
        out += sp.feed(text[i : i + size])
    out += sp.flush()
    assert [(s.text, s.new_line) for s in out] == [
        (s.text, s.new_line) for s in split_sentences(text)
    ]


def test_streamed_sentence_waits_for_trailing_marker():
    sp = SentenceSplitter()
    assert sp.feed("Leave is 16 weeks. ") == []  # a marker may still follow
    assert sp.feed("[S1] Next") == [Segment("Leave is 16 weeks. [S1]", True)]


# ---------- checking one sentence ----------


def check(text, question=""):
    return check_sentence(Segment(text), PASSAGES, S, question)


def test_supported_sentence_is_kept():
    c = check("The primary carer gets 16 weeks of parental leave at full pay [S1].")
    assert c.kind == "fact" and c.cited == [1]


def test_markers_are_rewritten_tidily():
    c = check("London hotels cost at most £180 per night [S2, S9].")
    assert c.kind == "fact"
    assert c.text == "London hotels cost at most £180 per night [S2]."  # S9 doesn't exist


def test_citation_to_missing_source_only_is_removed():
    c = check("London hotels cost at most £180 per night [S7].")
    assert c.kind == "removed" and "doesn't exist" in c.reason


def test_uncited_sentence_is_removed():
    c = check("London hotels cost at most £180 per night.")
    assert c.kind == "removed" and c.reason == "no citation"


def test_wrong_number_is_removed():
    c = check("The primary carer gets 20 weeks of parental leave at full pay [S1].")
    assert c.kind == "removed" and "20" in c.reason


def test_number_from_the_question_may_be_restated():
    c = check("The Finance Director must approve a £25,000 purchase [S4].",
              question="Who must approve a £25,000 purchase?")  # fmt: skip
    assert c.kind == "fact"
    assert check("The Finance Director must approve a £25,000 purchase [S4].").kind == "removed"


def test_invented_name_is_removed():
    c = check("The Head of IT is Priya Shah [S3].")
    assert c.kind == "removed" and "Priya" in c.reason
    assert check("The Head of IT is Daniel Reyes [S3].").kind == "fact"


def test_unrelated_sentence_citing_a_real_source_is_removed():
    c = check("Staff receive free gym membership and a company car [S1].")
    assert c.kind == "removed" and "words" in c.reason


def test_cited_wrong_passage_is_removed():
    # The fact is true, but [S1] (parental leave) doesn't say it.
    c = check("London hotels cost at most £180 per night [S1].")
    assert c.kind == "removed"


def test_overlap_check_can_be_switched_off():
    s = Settings(_env_file=None, citation_overlap_check=False)
    c = check_sentence(Segment("Staff get a company car [S1]."), PASSAGES, s)
    assert c.kind == "fact"


@pytest.mark.parametrize(
    "text",
    [
        "I couldn't find this in the documents.",
        "I couldn’t find the 2025 figure.",
        "The documents do not mention a Paris office.",
        "There is no information about the canteen menu.",
        "The bonus targets for 2026 are listed, but there is no data for 2025 [S1].",
    ],
)
def test_not_found_sentences(text):
    assert is_not_found(text)
    assert check(text).kind == "not_found"


def test_marker_only_sentence_is_removed():
    assert check("[S1].").kind == "removed"


# ---------- whole answers ----------


def test_good_answer_passes_unchanged():
    raw = ("The primary carer gets 16 weeks of parental leave at full pay [S1]. "
           "After that, 23 weeks are paid at statutory pay [S1].")  # fmt: skip
    f = filter_answer(raw, PASSAGES, S)
    assert not f.refused and f.text() == raw and f.cited == [1] and not f.removed


def test_invalid_citations_are_cleaned_and_unsupported_sentences_removed():
    raw = ("The primary carer gets 16 weeks of parental leave at full pay [S1][S8]. "
           "Fathers get 6 months off [S1]. London hotels cost up to £180 [S2]. "
           "Everyone loves the policy.")  # fmt: skip
    f = filter_answer(raw, PASSAGES, S)
    assert f.text() == ("The primary carer gets 16 weeks of parental leave at full pay [S1]. "
                        "London hotels cost up to £180 [S2].")  # fmt: skip
    assert [r.reason for r in f.removed][1:] == ["no citation"]
    assert "[S8]" not in f.text() and f.cited == [1, 2]


def test_uncited_answer_is_refused():
    f = filter_answer("The primary carer gets 16 weeks. Hotels are £180.", PASSAGES, S)
    assert f.refused and f.text() == "" and len(f.removed) == 2


def test_model_saying_not_found_is_a_refusal():
    f = filter_answer("I couldn't find this in the documents.", PASSAGES, S)
    assert f.refused


def test_partial_answer_keeps_the_not_found_note():
    raw = ("London hotels cost up to £180 per night [S2]. "
           "I couldn't find the limit for Paris in the documents.")  # fmt: skip
    f = filter_answer(raw, PASSAGES, S)
    assert not f.refused and f.text() == raw


def test_lead_in_kept_only_before_a_supported_bullet():
    raw = "The hotel limits are:\n- London: £180 per night [S2]\n- UK: £120 [S2]"
    f = filter_answer(raw, PASSAGES, S)
    assert f.text() == raw
    f = filter_answer("The hotel limits are:\n- Paris: £300 [S2]", PASSAGES, S)
    assert f.refused and f.text() == ""


def test_nothing_is_released_before_enough_supported_sentences():
    s = Settings(_env_file=None, answer_min_supported_sentences=2)
    f = CitationFilter(PASSAGES, s)
    assert f.accept(Segment("London hotels cost up to £180 [S2].")) == []
    released = f.accept(Segment("Other UK hotels cost up to £120 [S2]."))
    assert len(released) == 2 and not f.refused
    f = CitationFilter(PASSAGES, s)
    f.accept(Segment("London hotels cost up to £180 [S2]."))
    assert f.finish() == [] and f.refused
