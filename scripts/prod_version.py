"""Which image version the production stack runs (APP_VERSION in .env), for deploys and rollbacks.

    python scripts/prod_version.py set abc1234   APP_VERSION=abc1234 (old → PREVIOUS_APP_VERSION)
    python scripts/prod_version.py previous       print PREVIOUS_APP_VERSION (empty if none)
    python scripts/prod_version.py current        print APP_VERSION

Only these two lines of .env are changed; every other line is kept exactly.
"""

import sys
from pathlib import Path

ENV = Path(__file__).resolve().parents[1] / ".env"


def read(text: str, key: str) -> str:
    for line in text.splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return ""


def write(text: str, key: str, value: str) -> str:
    lines, done = text.splitlines(), False
    for i, line in enumerate(lines):
        if line.startswith(f"{key}="):
            lines[i], done = f"{key}={value}", True
    if not done:
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def set_version(text: str, version: str) -> str:
    current = read(text, "APP_VERSION")
    if current and current != version:
        text = write(text, "PREVIOUS_APP_VERSION", current)
    return write(text, "APP_VERSION", version)


def main(argv: list[str]) -> int:
    text = ENV.read_text() if ENV.exists() else ""
    if len(argv) == 3 and argv[1] == "set" and argv[2].strip():
        ENV.write_text(set_version(text, argv[2].strip()))
        ENV.chmod(0o600)
        print(f"APP_VERSION={argv[2].strip()}")
        return 0
    if len(argv) == 2 and argv[1] in {"previous", "current"}:
        print(read(text, "PREVIOUS_APP_VERSION" if argv[1] == "previous" else "APP_VERSION"))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
