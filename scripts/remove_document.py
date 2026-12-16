"""Remove one company document everywhere: search index, database, stored file and cached
answers (the same removal the admin delete in the API uses).

Usage:
    uv run python scripts/remove_document.py travel_expenses_policy.docx
    make remove-document FILE=travel_expenses_policy.docx

Only company documents (not anyone's private "My documents" files) can be removed this way.
`make documents` lists the exact file names.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.api.removal import DocumentBusy, remove_document  # noqa: E402
from app.core.config import Settings, get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.core.models import Document  # noqa: E402


async def remove_company_document(sessionmaker, filename: str, settings: Settings,
                                  *, store=None) -> tuple[bool, str]:  # fmt: skip
    """(removed?, message for the person who typed the command)."""
    name = filename.strip()
    if not name:
        return False, "Give the file name, e.g. make remove-document FILE=old_policy.pdf"
    async with sessionmaker() as session:
        doc = (
            await session.execute(
                select(Document).where(Document.filename == name, Document.owner_id.is_(None))
            )
        ).scalar_one_or_none()
        if doc is None:
            return False, (f"No company document called '{name}'. "
                           "Run `make documents` to see the exact names.")  # fmt: skip
        try:
            out = await remove_document(session, doc, settings, store=store)
        except DocumentBusy:
            return False, f"'{name}' is still being processed. Try again in a minute."
    return True, (f"Removed '{out['filename']}': it is no longer searchable or listed "
                  f"({out['files_removed']} stored file(s) deleted).")  # fmt: skip


async def main(filename: str) -> int:
    s = get_settings()
    configure_logging("WARNING")
    engine = make_engine(s)
    try:
        ok, message = await remove_company_document(make_sessionmaker(engine), filename, s)
    finally:
        await engine.dispose()
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("filename", nargs="?", default="")
    sys.exit(asyncio.run(main(p.parse_args().filename)))
