"""Docker HEALTHCHECK for the production images: `python -m app.healthcheck api|ui`.

Exit 0 when the service answers on its own port inside the container, 1 otherwise.
(The slim images have no curl/wget, and this keeps addresses in settings.)
"""

import sys
import urllib.request

from app.core.config import Settings, get_settings


def url_for(kind: str, s: Settings) -> str:
    if kind == "api":
        return f"http://127.0.0.1:{s.api_port}/health"
    if kind == "ui":
        return f"http://127.0.0.1:{s.ui_port}/"
    raise ValueError(kind)


def check(url: str, timeout: float) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 (local address)
            return resp.status == 200
    except Exception:
        return False


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in {"api", "ui"}:
        print("usage: python -m app.healthcheck api|ui", file=sys.stderr)
        return 2
    s = get_settings()
    return 0 if check(url_for(argv[1], s), s.healthcheck_timeout_seconds) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
