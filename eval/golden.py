"""The golden set: test questions with the expected answer and source (`eval/golden.jsonl`).

One JSON object per line:

    id               unique, e.g. "fact-08"
    type             factual | table | multi_step | comparison | unanswerable | permission
    user             the demo user who asks (hr_manager reads everything; staff_member reads
                     only General and IT documents)
    question         what is asked
    history          optional earlier turns [{"role", "content"}] (follow-up questions)
    expected_answer  the correct answer in words (what the judge compares with)
    expected_sources file names in sample_docs/ the answer comes from ([] when none)
    facts            short exact strings that appear in those files (checked by a unit test)
    should_refuse    true when the assistant must say it can't find the answer
    quick            true for the 50 rows run by `make eval` (all rows: `make eval-full`)
"""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

QuestionType = Literal["factual", "table", "multi_step", "comparison", "unanswerable", "permission"]
TYPES: tuple[str, ...] = QuestionType.__args__
SUBSETS = ("quick", "all")


class GoldenItem(BaseModel):
    id: str
    type: QuestionType
    user: str
    question: str
    history: list[dict[str, str]] = Field(default_factory=list)
    expected_answer: str
    expected_sources: list[str] = Field(default_factory=list)
    facts: list[str] = Field(default_factory=list)
    should_refuse: bool = False
    quick: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> "GoldenItem":
        refuse_types = {"unanswerable", "permission"}
        if self.should_refuse != (self.type in refuse_types):
            raise ValueError(f"{self.id}: should_refuse must be true exactly for {refuse_types}")
        if not self.should_refuse and not self.expected_sources:
            raise ValueError(f"{self.id}: an answerable question needs expected_sources")
        return self


def load_golden(path: Path | str) -> list[GoldenItem]:
    items: list[GoldenItem] = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                items.append(GoldenItem(**json.loads(line)))
            except Exception as exc:
                raise ValueError(f"{path} line {n}: {exc}") from exc
    ids = [i.id for i in items]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: duplicate ids")
    return items


def select(items: list[GoldenItem], subset: str) -> list[GoldenItem]:
    if subset == "all":
        return list(items)
    if subset == "quick":
        return [i for i in items if i.quick]
    raise ValueError(f"unknown subset {subset!r}: use one of {SUBSETS}")
