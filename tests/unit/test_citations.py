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


def test_cited_wrong_passage_is_moved_to_the_passage_that_says_it():
    # The fact is true, but [S1] (parental leave) doesn't say it; [S2] (hotels) does.
    c = check("London hotels cost at most £180 per night [S1].")
    assert c.kind == "fact" and c.cited == [2] and c.repaired_from == [1]
    assert c.text == "London hotels cost at most £180 per night [S2]."


def test_cited_wrong_passage_is_removed_without_repair():
    s = Settings(_env_file=None, citation_repair=False)
    c = check_sentence(Segment("London hotels cost at most £180 per night [S1]."), PASSAGES, s)
    assert c.kind == "removed" and "180" in c.reason


def test_repair_never_rescues_an_unsupported_sentence():
    # No passage says 20 weeks or names Priya: still removed, whatever it cites.
    assert check("The primary carer gets 20 weeks of parental leave [S2].").kind == "removed"
    assert check("The Head of IT is Priya Shah [S1].").kind == "removed"
    # An uncited sentence is not given a marker: the model must cite.
    assert check("London hotels cost at most £180 per night.").reason == "no citation"


def test_repair_picks_the_best_ranked_supporting_passage():
    passages = ["Unrelated text about parking.", "London hotel cap: £180 per night.",
                "Hotels in London: at most £180 per night."]  # fmt: skip
    c = check_sentence(Segment("London hotels cost at most £180 per night [S1]."), passages, S)
    assert c.cited == [2] and c.text.endswith("[S2].")


def test_repair_replaces_every_marker_group_with_one():
    c = check("London hotels cost at most £180 [S1] per night [S1, S3].")
    assert c.kind == "fact" and c.text == "London hotels cost at most £180 [S2] per night."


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


# ---------- Step 9: worked-out numbers, years and quarters ----------

LEAVE = ["Annual leave\nEmployees get 25 working days per year plus public holidays. Leave rises "
         "by 1 day for every 2 full years of service, up to 30 days."]  # fmt: skip
MILES = ["Mileage\nOwn car: 45p per mile for the first 10,000 miles in a tax year, then 25p."]
HOLIDAYS = [
    "company_holidays_2027.xlsx — Public holidays 2027\n| 2027-01-01 | Friday | "
    "New Year's Day |\n| 2027-12-27 | Monday | Christmas Day (substitute day) |"
]
BUDGET = ["q3_2026_budget_summary.pdf — Comments\nIT had the largest overspend because the "
          "laptop refresh planned for Q4 was brought forward. The full-year IT budget is "
          "unchanged."]  # fmt: skip


def test_difference_with_its_numbers_written_out_is_kept():
    c = check("The London hotel cap of £180 is £60 higher than the £120 cap elsewhere [S2].")
    assert c.kind == "fact", c.reason


def test_difference_without_its_numbers_is_removed():
    # £60 can be worked out from the passage, but the sentence doesn't show where it comes from.
    c = check("The London hotel cap is £60 higher than elsewhere [S2].")
    assert c.kind == "removed" and "60" in c.reason


def test_calculation_can_use_earlier_sentences_and_the_question():
    f = filter_answer(
        "Employees get 25 working days of annual leave [S1]. With 6 full years of service you "
        "get 3 extra days, 1 day for every 2 full years [S1]. That makes 28 working days in "
        "total [S1].", LEAVE, S, question="How many days of leave with 6 full years of service?",
    )  # fmt: skip
    assert not f.refused and not f.removed, f.removed
    assert "28 working days" in f.text()


def test_mileage_calculation_with_pence_is_kept():
    f = filter_answer(
        "The first 10,000 miles are paid at 45p, which is £4,500 [S1]. The other 2,000 miles "
        "are paid at 25p, which is £500 [S1]. In total you are paid £5,000 [S1].",
        MILES, S, question="If I drive 12,000 business miles, how much mileage will I be paid?",
    )  # fmt: skip
    assert not f.removed, [r.reason for r in f.removed]


def test_wrong_calculation_is_removed():
    f = filter_answer("Employees get 25 working days [S1]. 6 full years give 3 extra days, 1 "
                      "day for every 2 full years [S1]. That makes 29 working days [S1].",
                      LEAVE, S, question="How much leave after 6 full years?")  # fmt: skip
    assert [r.reason for r in f.removed] == ["number 29 is not in the cited passage"]


def test_arithmetic_can_be_switched_off():
    off = Settings(_env_file=None, citation_allow_arithmetic=False)
    c = check_sentence(Segment("The London cap of £180 is £60 above the £120 one [S2]."),
                       PASSAGES, off)  # fmt: skip
    assert c.kind == "removed"


def test_year_from_the_question_is_not_enough():
    # The 2027 calendar relabelled as 2026: "2026" is only in the question.
    c = check_sentence(
        Segment("The company observes New Year's Day on 2026-01-01 [S1]."),
        HOLIDAYS,
        S,
        "Which public holidays does the company observe in 2026?",
    )
    assert c.kind == "removed" and "year 2026" in c.reason
    ok = check_sentence(Segment("The company observes New Year's Day on 2027-01-01 [S1]."),
                        HOLIDAYS, S, "Which public holidays are there in 2027?")  # fmt: skip
    assert ok.kind == "fact"


def test_year_in_the_source_label_counts():
    c = check_sentence(Segment("In 2027 the Christmas Day substitute day is Monday 2027-12-27 "
                               "[S1]."), HOLIDAYS, S)  # fmt: skip
    assert c.kind == "fact", c.reason


def test_quarter_with_year_must_be_in_the_passage():
    c = check_sentence(Segment("IT's budget for Q4 2026 is unchanged [S1]."), BUDGET, S,
                       "What was IT's budget for Q4 2026?")  # fmt: skip
    assert c.kind == "removed" and "Q4 2026" in c.reason
    ok = check_sentence(Segment("The laptop refresh planned for Q4 was brought forward [S1]."),
                        BUDGET, S)  # fmt: skip
    assert ok.kind == "fact"


def test_strict_periods_can_be_switched_off():
    off = Settings(_env_file=None, citation_strict_periods=False)
    c = check_sentence(Segment("The company observes New Year's Day on 2026-01-01 [S1]."),
                       HOLIDAYS, off, "Which public holidays are observed in 2026?")  # fmt: skip
    assert c.kind == "fact"


def test_calculation_wording_with_pounds_and_pence_decimals_is_kept():
    f = filter_answer(
        "You are paid 45p per mile for the first 10,000 miles [S1]. This amounts to £4,500.00 "
        "[S1]. The other 2,000 miles at 25p come to £500.00 [S1]. In total you are paid "
        "£5,000.00 [S1].",
        MILES,
        S,
        question="If I drive 12,000 business miles, how much mileage will I be paid?",
    )
    assert not f.removed, [r.reason for r in f.removed]


def test_possessive_names_are_checked_without_the_s():
    c = check("The cap in London is £180, and elsewhere's cap is £120 [S2].")
    assert c.kind == "fact", c.reason
    hotels = ["Hotels\n| London | £180 |\n| Manchester | £120 |"]
    ok = check_sentence(Segment("London's cap is £180 and Manchester's is £120 [S1]."), hotels, S)
    assert ok.kind == "fact", ok.reason
    bad = check_sentence(Segment("London's cap is £180 and Leeds's is £120 [S1]."), hotels, S)
    assert bad.kind == "removed" and "Leeds" in bad.reason


def test_a_rate_from_the_passage_may_be_used_without_writing_it_out():
    f = filter_answer(
        "Annual leave is 25 working days per year [S1]. Someone with 6 full years of service "
        "gets an additional 3 days of annual leave [S1]. That makes 28 days in total [S1].",
        LEAVE, S, question="How many days of leave with 6 full years of service?",
    )  # fmt: skip
    assert not f.removed, [r.reason for r in f.removed]
    off = Settings(_env_file=None, citation_arithmetic_passage_operand=False)
    g = filter_answer(
        "Someone with 6 full years of service gets an additional 3 days of annual leave [S1].",
        LEAVE, off, question="How many days of leave with 6 full years of service?",
    )  # fmt: skip
    assert g.refused


def test_a_passage_number_cannot_complete_a_sum_or_difference():
    # 29 = 30 - 1 with "up to 30 days" only in the passage: still removed.
    f = filter_answer("Leave rises by 1 day for every 2 full years [S1]. You get 29 days [S1].",
                      LEAVE, S)  # fmt: skip
    assert [r.reason for r in f.removed] == ["number 29 is not in the cited passage"]


# ---------- 2026-12-17: wrong marker on a true fact, and sentences left dangling ----------
SICK = [
    "2. Leave entitlements\n| Leave type | Entitlement | Pay |\n| Sick leave | 10 working days "
    "per rolling 12 months | Full pay |",
    "5. Pay and benefits\nSalaries are paid monthly on the last working day of the month. "
    "Annual leave is 25 days plus public holidays.",
]


def test_sick_leave_answer_seen_live_is_repaired():
    # qwen3:8b's real reply: the fact sits in [S1] but it cited [S2]. Before the fix only the
    # second sentence survived ("These days are paid in full [S2].") and made no sense.
    raw = ("Sick leave provides 10 working days per rolling 12 months [S2]. "
           "These days are paid in full [S2].")  # fmt: skip
    f = filter_answer(raw, SICK, S, question="How many days of sick leave are paid in full?")
    assert f.text().startswith("Sick leave provides 10 working days per rolling 12 months [S1].")
    assert not f.refused


def test_sentence_referring_to_a_removed_sentence_is_removed():
    s = Settings(_env_file=None, citation_repair=False)
    raw = ("Sick leave provides 10 working days per rolling 12 months [S2]. "
           "These days are paid in full [S2].")  # fmt: skip
    f = filter_answer(raw, SICK, s)
    assert f.refused and f.text() == ""
    assert [r.reason for r in f.removed] == ["number 10 is not in the cited passage",
                                             "refers to a removed sentence"]  # fmt: skip


def test_referring_back_is_fine_after_a_kept_sentence():
    raw = ("Sick leave provides 10 working days per rolling 12 months [S1]. "
           "These days are paid in full [S1].")  # fmt: skip
    f = filter_answer(raw, SICK, S)
    assert not f.removed and "These days are paid in full [S1]." in f.text()


def test_dangling_rule_can_be_switched_off():
    s = Settings(_env_file=None, citation_repair=False, citation_drop_dangling=False)
    raw = ("Sick leave provides 10 working days per rolling 12 months [S2]. "
           "These days are paid in full [S2].")  # fmt: skip
    assert filter_answer(raw, SICK, s).text() == "These days are paid in full [S2]."


@pytest.mark.parametrize("start", ["This", "It", "They", "Those", "- These", "Its"])
def test_refers_back_words(start):
    s = Settings(_env_file=None, citation_repair=False)
    raw = f"The car allowance is £900 [S1]. {start} days are paid in full [S2]."
    f = filter_answer(raw, SICK, s)
    assert [r.reason for r in f.removed][-1] == "refers to a removed sentence"
