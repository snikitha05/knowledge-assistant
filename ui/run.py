"""Start the chat screen: `python -m ui.run --host … --port …` (what `make ui` and the production
image run). Same as `chainlit run ui/app.py …`, but applies ui/otel_compat.py first, because
Chainlit's own command imports Chainlit before it loads ui/app.py."""

import sys

import ui.otel_compat  # noqa: F401  (must come before Chainlit is imported)


def main() -> None:
    from chainlit.cli import cli

    sys.argv = ["chainlit", "run", "ui/app.py", *sys.argv[1:]]
    cli()


if __name__ == "__main__":
    main()
