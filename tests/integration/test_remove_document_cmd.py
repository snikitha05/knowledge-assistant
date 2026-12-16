"""`make remove-document FILE=…` (scripts/remove_document.py) on the throw-away database:
removes only the company document of that name (never someone's private file with the same
name), deletes its stored file and search passages, and refuses unknown or busy documents.
"""

import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.models import Document, IngestionJob, User

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from remove_document import remove_company_document  # noqa: E402

pytestmark = pytest.mark.integration


class Store:
    def __init__(self):
        self.deleted: list[str] = []

    def delete_document(self, doc_id):
        self.deleted.append(doc_id)


@pytest.fixture
def settings(test_db_settings):
    tag = uuid.uuid4().hex[:8]
    return test_db_settings.model_copy(update={
        "retrieval_cache_prefix": f"test:{tag}:cache:",
        "retrieval_index_version_key": f"test:{tag}:index_version",
    })  # fmt: skip


def doc(name, storage, owner=None, status="done"):
    return Document(filename=name, file_type="csv", storage_path=storage, department="General",
                    allowed_roles=[] if owner else ["all"], uploaded_by="test", status=status,
                    owner_id=owner)  # fmt: skip


async def test_removes_only_the_company_document(sessionmaker, settings):
    name = f"old_policy_{uuid.uuid4().hex[:6]}.csv"
    company_file, private_file = f"{uuid.uuid4().hex}.csv", f"{uuid.uuid4().hex}.csv"
    for f in (company_file, private_file):
        (settings.upload_dir / f).write_bytes(b"a,b\n1,2\n")
    async with sessionmaker() as s:
        owner = User(username=f"alice_{uuid.uuid4().hex[:6]}", roles=["staff"],
                     departments=["General"])  # fmt: skip
        s.add(owner)
        await s.flush()
        company, private = doc(name, company_file), doc(name, private_file, owner=owner.id)
        s.add_all([company, private])
        await s.commit()
        company_id, private_id = company.id, private.id

    store = Store()
    ok, message = await remove_company_document(sessionmaker, name, settings, store=store)
    assert ok and "Removed" in message
    assert set(store.deleted) == {str(company_id)}
    assert not (settings.upload_dir / company_file).exists()
    assert (settings.upload_dir / private_file).exists()  # alice's own file is untouched
    async with sessionmaker() as s:
        assert await s.get(Document, company_id) is None
        assert await s.get(Document, private_id) is not None

    # Now only alice's private file has that name: the command must not touch it.
    ok, message = await remove_company_document(sessionmaker, name, settings, store=store)
    assert not ok and "No company document" in message
    assert set(store.deleted) == {str(company_id)}


async def test_unknown_empty_and_busy(sessionmaker, settings):
    store = Store()
    ok, message = await remove_company_document(sessionmaker, "nope.pdf", settings, store=store)
    assert not ok and "make documents" in message
    ok, message = await remove_company_document(sessionmaker, "  ", settings, store=store)
    assert not ok and "FILE=" in message

    name = f"busy_{uuid.uuid4().hex[:6]}.csv"
    async with sessionmaker() as s:
        d = doc(name, None, status="processing")
        s.add(d)
        await s.flush()
        s.add(IngestionJob(document_id=d.id, filename=name, department="General",
                           allowed_roles=["all"], uploaded_by="test",
                           status="processing"))  # fmt: skip
        await s.commit()
    ok, message = await remove_company_document(sessionmaker, name, settings, store=store)
    assert not ok and "still being processed" in message and store.deleted == []
    async with sessionmaker() as s:
        assert (await s.execute(select(Document).where(Document.filename == name))).first()
