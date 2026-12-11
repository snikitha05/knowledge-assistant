"""Plain-text/markdown pieces of the chat screen (no Chainlit imports, so they are easy to test)."""

import mimetypes

from app.core.config import Settings

FINISHED = {"done", "failed", "duplicate", "skipped_unchanged"}


def where(source: dict) -> str:
    """'Annual leave › 3. Parental leave' (the title is shown separately)."""
    path = [p for p in source.get("heading_path") or [] if p]
    return " › ".join(path[1:]) or source.get("title") or ""


def source_line(source: dict) -> str:
    page = f", page {source['page']}" if source.get("page") else ""
    section = where(source)
    section = f" — {section}" if section else ""
    return f"{source['id']}: {source.get('source', '')}{section}{page}"


def source_panel(source: dict) -> str:
    """What the side panel shows when a citation is clicked: file, section, page, the exact
    passage, and a link to open the original file."""
    lines = [f"### {source['id']} · {source.get('source', '')}", ""]
    if source.get("title") and source.get("title") != source.get("source"):
        lines.append(f"**Document:** {source['title']}  ")
    section = where(source)
    if section:
        lines.append(f"**Section:** {section}  ")
    if source.get("page"):
        lines.append(f"**Page:** {source['page']}  ")
    lines += ["", "**Exact passage used:**", ""]
    text = (source.get("text") or source.get("snippet") or "").strip()
    # Markdown tables and lists are kept as they are; plain text is quoted.
    if text.lstrip().startswith("|"):
        lines.append(text)
    else:
        lines += ["> " + line if line.strip() else ">" for line in text.splitlines()]
    if source.get("url"):
        lines += ["", f"[📄 Open the original file]({source['url']})"]
    return "\n".join(lines)


def sources_footer(sources: list[dict]) -> str:
    if not sources:
        return ""
    items = "\n".join(f"- {source_line(s)}" for s in sources)
    hint = f"click a citation such as {sources[0]['id']} to see the passage"
    return f"\n\n**Sources** ({hint}):\n{items}"


def accept_types(settings: Settings) -> dict[str, list[str]]:
    """{mime type: [extensions]} for the file picker, from `supported_extensions`."""
    out: dict[str, list[str]] = {}
    for ext in settings.supported_extensions:
        mime = mimetypes.guess_type(f"file{ext}")[0] or "application/octet-stream"
        out.setdefault(mime, []).append(ext)
    return out


def role_choices(settings: Settings) -> list[tuple[str, str]]:
    """(label, allowed_roles value) for "who may read this document?"."""
    everyone = settings.everyone_role
    admins = settings.document_admin_roles
    out = [(f"Everyone in that department ({everyone})", everyone)]
    for role in settings.ui_upload_role_choices:
        if role == everyone or role in admins:
            continue
        out.append((f"Only {role} (and {', '.join(admins)})", ",".join([role, *admins])))
    out.append((f"Only {', '.join(admins)}", ",".join(admins)))
    return out


def job_text(job: dict) -> str:
    status = job.get("status")
    name = job.get("filename", "the file")
    if status == "done" and job.get("searchable"):
        return f"✅ **{name}** is ready. You can ask questions about it now."
    if status == "done":
        return f"⏳ **{name}** was read; now adding it to the search index…"
    if status == "skipped_unchanged":
        return (f"ℹ️ **{name}** is unchanged since the last upload, so it was not read again "
                "(any change to who may read it has been applied).")  # fmt: skip
    if status == "duplicate":
        return f"ℹ️ **{name}** was not added: {job.get('message') or 'it duplicates a document.'}"
    if status == "failed":
        return f"❌ **{name}** could not be read: {job.get('error') or 'unknown error'}"
    label = job.get("status_label") or status or "queued"
    return f"⏳ **{name}**: {label}…"


def job_finished(job: dict) -> bool:
    if job.get("status") == "done":
        return bool(job.get("searchable"))
    return job.get("status") in FINISHED


def documents_table(docs: list[dict]) -> str:
    if not docs:
        return "There are no documents you may read yet."
    rows = ["| Document | Department | Who may read | Ready to ask |", "|---|---|---|---|"]
    for d in docs:
        ready = "yes" if d.get("searchable") else (d.get("status") or "")
        roles = ", ".join(d.get("allowed_roles") or [])
        rows.append(f"| {d.get('filename', '')} | {d.get('department', '')} | {roles} | {ready} |")
    return f"**{len(docs)} documents you can ask about:**\n\n" + "\n".join(rows)


def greeting(user: dict) -> str:
    name = user.get("display_name") or user.get("username")
    deps = ", ".join(user.get("departments") or [])
    roles = ", ".join(user.get("roles") or [])
    lines = [
        f"Hello **{name}**! Ask me anything about the company documents.",
        "",
        f"You can read documents of these departments: **{deps}** (your roles: {roles}).",
        "Every fact in my answers is followed by a citation like **S1**: click it to see the "
        "exact passage and open the file. Use 👍 / 👎 under an answer to tell us if it helped.",
    ]
    if user.get("can_manage_documents"):
        lines.append("As an admin you can also **upload a document** with the button below.")
    return "\n".join(lines)
