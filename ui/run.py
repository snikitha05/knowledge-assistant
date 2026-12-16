"""Start the chat screen: `python -m ui.run --host … --port …` (what `make ui` and the production
image run). Same as `chainlit run ui/app.py …`, but applies ui/otel_compat.py first, because
Chainlit's own command imports Chainlit before it loads ui/app.py.

Before Chainlit starts, settings are applied to its config in memory (.chainlit/config.toml is
never changed on the Mac):
- addresses in UI_ALLOW_ORIGINS (e.g. the public link of `make share`) join allow_origins;
- the app name/description, and the link-preview address + picture, become ours (Chainlit's
  defaults point at Chainlit's GitHub page and banner)."""

import sys

import ui.otel_compat  # noqa: F401  (must come before Chainlit is imported)


def merged_origins(current: list[str], extra: list[str]) -> list[str]:
    """Chainlit's configured origins plus the extra ones ("*" already allows everything)."""
    if "*" in current:
        return current
    return list(dict.fromkeys([*current, *(o.rstrip("/") for o in extra if o)]))


def branding(settings) -> dict[str, str]:
    """Chainlit UI fields: name, description and, for a public https address, the preview."""
    out = {"name": settings.ui_app_name, "description": settings.ui_app_description}
    public = settings.public_api_url.rstrip("/")
    if public.startswith("https://"):
        out["custom_meta_url"] = public
        out["custom_meta_image_url"] = public + settings.ui_meta_image_path
    return out


def main() -> None:
    from chainlit.cli import cli
    from chainlit.config import config

    from app.core.config import get_settings

    s = get_settings()
    config.project.allow_origins = merged_origins(
        list(config.project.allow_origins), s.ui_allow_origins
    )
    for field, value in branding(s).items():
        setattr(config.ui, field, value)
    sys.argv = ["chainlit", "run", "ui/app.py", *sys.argv[1:]]
    cli()


if __name__ == "__main__":
    main()
