"""CSV and Excel parser (pandas). Every sheet becomes one table with its header row kept."""

import datetime as dt
import math
from pathlib import Path

import pandas as pd

from app.ingestion.types import Block, ParsedDocument, Section, Table


def _fmt(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        if math.isnan(value):
            return ""
        return str(int(value)) if value.is_integer() else repr(value)
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time(0) else value.isoformat(" ")
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value).strip()


def _frame_to_table(df: pd.DataFrame, caption: str | None) -> Table:
    df = df.dropna(how="all").dropna(axis=1, how="all")
    headers = [_fmt(c) if not str(c).startswith("Unnamed:") else "" for c in df.columns]
    rows = [[_fmt(v) for v in row] for row in df.itertuples(index=False)]
    return Table(headers=headers, rows=rows, caption=caption)


def _section(name: str, table: Table) -> Section:
    return Section(
        heading=name,
        heading_path=[name],
        level=1,
        blocks=[Block(kind="table", text=table.to_markdown(), table=table)],
    )


def parse_csv(path: Path) -> ParsedDocument:
    # Read every value as text so numbers like "0012" or "52000" stay exactly as written.
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding_errors="replace")
    title = path.stem.replace("_", " ")
    table = _frame_to_table(df, caption=None)
    return ParsedDocument(
        title=title, file_type="csv", parser="pandas", sections=[_section(title, table)]
    )


def parse_excel(path: Path) -> ParsedDocument:
    sheets = pd.read_excel(path, sheet_name=None, dtype=object, engine="openpyxl")
    sections = [_section(name, _frame_to_table(df, caption=name)) for name, df in sheets.items()]
    return ParsedDocument(
        title=path.stem.replace("_", " "),
        file_type="xlsx",
        parser="pandas",
        page_count=len(sections),
        sections=sections,
    )
