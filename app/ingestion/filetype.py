"""Check that an uploaded file really is what its name says, before it is stored or parsed.

The extension decides which parser runs, so a renamed file (a program called `report.pdf`, a zip
called `notes.docx`) is refused here with a plain message. Checks per type:

- PDF: starts with `%PDF-` (a few junk bytes before it are allowed, as PDF readers do);
- Word / PowerPoint / Excel: a valid zip holding that format's main part (`word/document.xml`,
  `ppt/presentation.xml`, `xl/workbook.xml`), not too large once unpacked (zip bombs);
- PNG / JPEG / TIFF: the format's signature bytes;
- CSV / HTML: text (UTF-8 or Windows-1252) without NUL bytes; HTML must contain a tag.
"""

import io
import zipfile
from pathlib import Path

from app.core.config import Settings, get_settings

OFFICE_PARTS = {
    ".docx": ("word/document.xml", "a Word document"),
    ".pptx": ("ppt/presentation.xml", "a PowerPoint presentation"),
    ".xlsx": ("xl/workbook.xml", "an Excel workbook"),
}
IMAGE_SIGNATURES = {
    ".png": ((b"\x89PNG\r\n\x1a\n",), "a PNG image"),
    ".jpg": ((b"\xff\xd8\xff",), "a JPEG image"),
    ".jpeg": ((b"\xff\xd8\xff",), "a JPEG image"),
    ".tif": ((b"II*\x00", b"MM\x00*"), "a TIFF image"),
    ".tiff": ((b"II*\x00", b"MM\x00*"), "a TIFF image"),
}
TEXT_TYPES = {".csv": "a CSV file", ".html": "a web page", ".htm": "a web page"}
PDF_HEADER_WINDOW = 1024


class FileTypeError(ValueError):
    """The file's contents don't match its name (shown to the user as-is)."""


def _not_a(name: str, what: str) -> FileTypeError:
    return FileTypeError(
        f"'{name}' does not look like {what}. Please check the file and try again."
    )


def _check_office(name: str, data: bytes, ext: str, s: Settings) -> None:
    part, what = OFFICE_PARTS[ext]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            names = {i.filename for i in infos}
            unpacked = sum(i.file_size for i in infos)
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        raise _not_a(name, what) from exc
    if part not in names or "[Content_Types].xml" not in names:
        raise _not_a(name, what)
    if unpacked > s.filetype_zip_max_uncompressed_mb * 1024 * 1024:
        raise FileTypeError(f"'{name}' is too large once unpacked, so it can't be read safely.")


def _text_sample(name: str, data: bytes, what: str, s: Settings) -> str:
    sample = data[: s.filetype_text_sniff_bytes]
    if b"\x00" in sample:
        raise _not_a(name, what)
    # A UTF-8 character may be cut at the end of a sample: allow dropping up to 3 bytes.
    cuts = range(4) if len(data) > len(sample) else range(1)
    for encoding in ("utf-8-sig", "cp1252"):
        for cut in cuts:
            try:
                return sample[: len(sample) - cut].decode(encoding)
            except UnicodeDecodeError:
                continue
    raise _not_a(name, what)


def check_content(filename: str, data: bytes, settings: Settings | None = None) -> None:
    """Raise FileTypeError if `data` is not the kind of file the extension promises.
    Extensions without a check here are left to the parser (none are supported today)."""
    s = settings or get_settings()
    name = Path(filename).name
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        if b"%PDF-" not in data[:PDF_HEADER_WINDOW]:
            raise _not_a(name, "a PDF")
    elif ext in OFFICE_PARTS:
        _check_office(name, data, ext, s)
    elif ext in IMAGE_SIGNATURES:
        signatures, what = IMAGE_SIGNATURES[ext]
        if not data.startswith(signatures):
            raise _not_a(name, what)
    elif ext in TEXT_TYPES:
        what = TEXT_TYPES[ext]
        text = _text_sample(name, data, what, s)
        if ext in (".html", ".htm") and "<" not in text:
            raise _not_a(name, what)
