"""Load prompts from `prompts/*.yaml` (CLAUDE.md rule 3). Every prompt must have a `version`."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from app.core.config import get_settings


class PromptError(ValueError):
    pass


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    system: str
    user: str

    @property
    def tag(self) -> str:
        """`name@version`, e.g. for cache keys and logs."""
        return f"{self.name}@{self.version}"

    def render(self, **values: str) -> list[dict[str, str]]:
        """Chat messages with `{placeholders}` in the user template filled in."""
        try:
            user = self.user.format(**values)
        except KeyError as exc:
            raise PromptError(f"prompt '{self.name}' needs a value for {exc}") from exc
        return [{"role": "system", "content": self.system.strip()},
                {"role": "user", "content": user.strip()}]  # fmt: skip


def parse_prompt(data: dict, name: str) -> Prompt:
    if not isinstance(data, dict):
        raise PromptError(f"prompt '{name}' is not a mapping")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise PromptError(f"prompt '{name}' needs a whole-number `version` of 1 or more")
    for key in ("system", "user"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise PromptError(f"prompt '{name}' needs a non-empty `{key}`")
    return Prompt(name=data.get("name", name), version=version, system=data["system"],
                  user=data["user"])  # fmt: skip


@lru_cache
def load_prompt(name: str, directory: Path | None = None) -> Prompt:
    folder = directory or get_settings().prompts_dir
    path = Path(folder) / f"{name}.yaml"
    if not path.is_file():
        raise PromptError(f"prompt file not found: {path}")
    return parse_prompt(yaml.safe_load(path.read_text(encoding="utf-8")), name)
