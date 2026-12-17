"""User-facing guardrail messages from `prompts/guardrails.yaml` (versioned, like every prompt)."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from app.core.config import get_settings

REQUIRED = ("injection", "jailbreak", "prompt_leak", "pii_fishing", "toxicity", "off_topic",
            "too_long", "rate_limited")  # fmt: skip


class MessagesError(ValueError):
    pass


@dataclass(frozen=True)
class GuardMessages:
    name: str
    version: int
    messages: dict[str, str]

    @property
    def tag(self) -> str:
        return f"{self.name}@{self.version}"

    def get(self, key: str, **values) -> str:
        text = self.messages.get(key) or self.messages["injection"]
        return text.format(**values) if values else text


def parse_messages(data: dict, name: str) -> GuardMessages:
    if not isinstance(data, dict):
        raise MessagesError(f"'{name}' is not a mapping")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise MessagesError(f"'{name}' needs a whole-number `version` of 1 or more")
    msgs = data.get("messages")
    if not isinstance(msgs, dict):
        raise MessagesError(f"'{name}' needs a `messages` mapping")
    missing = [k for k in REQUIRED if not str(msgs.get(k) or "").strip()]
    if missing:
        raise MessagesError(f"'{name}' is missing messages: {', '.join(missing)}")
    clean = {k: " ".join(str(v).split()) for k, v in msgs.items()}
    return GuardMessages(data.get("name", name), version, clean)


@lru_cache
def load_messages(name: str | None = None, directory: Path | None = None) -> GuardMessages:
    s = get_settings()
    name = name or s.guard_messages_file
    path = Path(directory or s.prompts_dir) / f"{name}.yaml"
    if not path.is_file():
        raise MessagesError(f"guardrail messages not found: {path}")
    return parse_messages(yaml.safe_load(path.read_text(encoding="utf-8")), name)
