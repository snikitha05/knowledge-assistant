"""Load prompts from `prompts/*.yaml` (project rule: every prompt lives there).

Every prompt must have a `version`."""

from dataclasses import dataclass, field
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
    # Other text fields of the YAML file (e.g. the answer prompt's `refusal` message).
    extras: dict[str, str] = field(default_factory=dict)

    @property
    def tag(self) -> str:
        """`name@version`, e.g. for cache keys and logs."""
        return f"{self.name}@{self.version}"

    def render(self, **values: str) -> list[dict[str, str]]:
        """Chat messages with `{placeholders}` in the system and user templates filled in."""
        try:
            system = self.system.format(**values)
            user = self.user.format(**values)
        except KeyError as exc:
            raise PromptError(f"prompt '{self.name}' needs a value for {exc}") from exc
        return [{"role": "system", "content": system.strip()},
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
    extras = {k: str(v).strip() for k, v in data.items()
              if k not in {"name", "version", "description", "system", "user"}
              and isinstance(v, str | int | float)}  # fmt: skip
    return Prompt(name=data.get("name", name), version=version, system=data["system"],
                  user=data["user"], extras=extras)  # fmt: skip


@lru_cache
def load_prompt(name: str, directory: Path | None = None) -> Prompt:
    folder = directory or get_settings().prompts_dir
    path = Path(folder) / f"{name}.yaml"
    if not path.is_file():
        raise PromptError(f"prompt file not found: {path}")
    return parse_prompt(yaml.safe_load(path.read_text(encoding="utf-8")), name)
