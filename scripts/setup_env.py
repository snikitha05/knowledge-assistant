"""Create .env from .env.example, replacing every CHANGE_ME with a random secret.

Never overwrites an existing .env. Secrets are hex (64 chars) so they are safe in URLs and shells,
and valid as Langfuse's 256-bit ENCRYPTION_KEY.
"""

import secrets
import sys
from pathlib import Path

PLACEHOLDER = "CHANGE_ME"


def render(template: str) -> str:
    lines = []
    for line in template.splitlines():
        if not line.lstrip().startswith("#") and line.endswith(f"={PLACEHOLDER}"):
            line = line[: -len(PLACEHOLDER)] + secrets.token_hex(32)
        lines.append(line)
    return "\n".join(lines) + "\n"


def main(root: Path) -> int:
    env, example = root / ".env", root / ".env.example"
    if env.exists():
        print(".env already exists — leaving it unchanged.")
        return 0
    env.write_text(render(example.read_text()))
    env.chmod(0o600)
    print(".env created with new random secrets.")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parent.parent))
