"""Create .env from .env.example, replacing every CHANGE_ME with a random secret.

If .env already exists, its values are never changed; only settings that are new in
.env.example (e.g. JWT_SECRET, added in Step 5) are appended, with fresh random secrets.
Secrets are hex (64 chars) so they are safe in URLs and shells, and valid as Langfuse's
256-bit ENCRYPTION_KEY.
"""

import secrets
import sys
from pathlib import Path

PLACEHOLDER = "CHANGE_ME"
CODE_PLACEHOLDER = "CHANGE_ME_CODE"
PASSWORD_PLACEHOLDER = "CHANGE_ME_PASSWORD"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def short_code() -> str:
    """An invite code people can type: 3 groups of 4 letters/digits (no 0/O/1/I/L)."""
    return "-".join("".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) for _ in range(3))


def typeable_password() -> str:
    """A login password people can type: 4 groups of 5 (lower case + digits, no 0/o/1/l/i),
    about 99 bits of randomness, e.g. `k3mxq-7prta-…`."""
    return "-".join("".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(5)) for _ in range(4))


def fill(line: str) -> str:
    """`KEY=CHANGE_ME` → random secret; a prefix is kept (`pk-lf-CHANGE_ME` → `pk-lf-<random>`).
    `KEY=CHANGE_ME_CODE` → a short code that can be typed (e.g. the sign-up invite code).
    `KEY=CHANGE_ME_PASSWORD` → a strong login password that can be typed (demo logins)."""
    if not line.lstrip().startswith("#") and "=" in line and line.endswith(PASSWORD_PLACEHOLDER):
        return line[: -len(PASSWORD_PLACEHOLDER)] + typeable_password()
    if not line.lstrip().startswith("#") and "=" in line and line.endswith(CODE_PLACEHOLDER):
        return line[: -len(CODE_PLACEHOLDER)] + short_code()
    if not line.lstrip().startswith("#") and "=" in line and line.endswith(PLACEHOLDER):
        return line[: -len(PLACEHOLDER)] + secrets.token_hex(32)
    return line


def render(template: str) -> str:
    return "\n".join(fill(line) for line in template.splitlines()) + "\n"


def keys_of(text: str) -> set[str]:
    return {
        line.split("=", 1)[0].strip()
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }


def missing_lines(template: str, existing: str) -> list[str]:
    """Settings in the template that .env does not have yet, with secrets filled in."""
    have = keys_of(existing)
    return [
        fill(line)
        for line in template.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
        and line.split("=", 1)[0].strip() not in have
    ]  # fmt: skip


def main(root: Path) -> int:
    env, example = root / ".env", root / ".env.example"
    if not env.exists():
        env.write_text(render(example.read_text()))
        env.chmod(0o600)
        print(".env created with new random secrets.")
        return 0
    current = env.read_text()
    added = missing_lines(example.read_text(), current)
    if not added:
        print(".env already exists and has every setting — leaving it unchanged.")
        return 0
    sep = "" if current.endswith("\n") or not current else "\n"
    env.write_text(current + sep + "\n# --- Added by `make setup` ---\n" + "\n".join(added) + "\n")
    env.chmod(0o600)
    names = ", ".join(line.split("=", 1)[0] for line in added)
    print(f".env kept; added new settings: {names}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parent.parent))
