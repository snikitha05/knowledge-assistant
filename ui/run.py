"""Start the chat screen: `python -m ui.run --host … --port …` (what `make ui` and the production
image run). Same as `chainlit run ui/app.py …`, but applies ui/otel_compat.py first, because
Chainlit's own command imports Chainlit before it loads ui/app.py.

Addresses in UI_ALLOW_ORIGINS (e.g. the public link of `make share`) are added to Chainlit's
allow_origins in memory, so .chainlit/config.toml is never changed on the Mac."""

import sys

import ui.otel_compat  # noqa: F401  (must come before Chainlit is imported)


def merged_origins(current: list[str], extra: list[str]) -> list[str]:
    """Chainlit's configured origins plus the extra ones ("*" already allows everything)."""
    if "*" in current:
        return current
    return list(dict.fromkeys([*current, *(o.rstrip("/") for o in extra if o)]))


def main() -> None:
    from chainlit.cli import cli
    from chainlit.config import config

    from app.core.config import get_settings

    config.project.allow_origins = merged_origins(
        list(config.project.allow_origins), get_settings().ui_allow_origins
    )
    sys.argv = ["chainlit", "run", "ui/app.py", *sys.argv[1:]]
    cli()


if __name__ == "__main__":
    main()
