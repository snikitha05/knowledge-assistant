# Add documents in bulk

**Use when:** many company documents need to be added at once (one or two can simply be
uploaded with the **Upload a document** button in the chat screen, as an admin).

Supported: PDF, Word (.docx), PowerPoint (.pptx), web pages (.html), scanned images (.png,
.jpg), CSV and Excel (.xlsx).

## 1. Put the files in one folder, with a manifest

Next to the files, create `manifest.yaml` saying which department each file belongs to and who
may read it (copy `sample_docs/manifest.yaml` as an example):

    documents:
    - file: travel_policy_2027.pdf
      title: Travel Policy 2027
      department: Finance      # HR, Finance, IT, General …
      allowed_roles:
      - all                    # everyone; or e.g. hr, admin for restricted files

**Careful:** a file that is not listed in the manifest goes to the `General` department and
**everyone** can read it. List every file, and especially every restricted one (pay, personal
data, budgets), with its allowed roles.

## 2. Upload them

On this Mac (with `make up` and `make run` running):

    make ingest DIR=path/to/folder

It uploads every file, waits for each to be read (scanned images take longest), prints a table
with each file's status, then adds them to the search index.

## 3. Check

    make documents

Every new file should say `done` with the right department. `unchanged, skipped` means the
same file was already there; `duplicate` means its text is already in another file.
Then ask a question about one of the new documents in the chat screen: the answer should cite
it.

**A file says `failed`:** the table shows why. Usually the file is damaged or password-protected:
open it on your computer, save it again (without a password), and run step 2 again (files that
already worked are skipped).

**Re-uploading a changed file** with the same name replaces the old version and its passages.
