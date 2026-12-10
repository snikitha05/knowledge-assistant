"""Download a web page so it can be ingested like an uploaded .html file.

Refuses internal addresses (localhost, 10.x, 192.168.x, cloud metadata...) unless allowed in
config, re-checks every redirect, and stops at the size limit.
"""

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx

from app.core.config import Settings, get_settings


class UrlFetchError(ValueError):
    pass


def filename_for_url(url: str) -> str:
    p = urlparse(url)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", f"{p.netloc}{p.path}").strip("_")[:150] or "page"
    return f"web/{slug}.html"


async def _check_host(url: str, settings: Settings) -> None:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise UrlFetchError("Only http:// and https:// addresses can be fetched.")
    if settings.url_fetch_allow_private_hosts:
        return
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(p.hostname, p.port or 443)
    except socket.gaierror as exc:
        raise UrlFetchError(f"Cannot find the website '{p.hostname}'.") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise UrlFetchError(f"'{p.hostname}' is an internal address and is not allowed.")


async def fetch_url(url: str, settings: Settings | None = None) -> tuple[bytes, str]:
    """Return (html bytes, final url)."""
    s = settings or get_settings()
    headers = {"User-Agent": s.url_fetch_user_agent, "Accept": "text/html,application/xhtml+xml"}
    async with httpx.AsyncClient(timeout=s.url_fetch_timeout_seconds, headers=headers) as client:
        for _ in range(s.url_fetch_max_redirects + 1):
            await _check_host(url, s)
            async with client.stream("GET", url, follow_redirects=False) as resp:
                if resp.is_redirect:
                    url = urljoin(url, resp.headers["location"])
                    continue
                if resp.status_code >= 400:
                    raise UrlFetchError(f"The website answered with error {resp.status_code}.")
                ctype = resp.headers.get("content-type", "")
                if "html" not in ctype:
                    raise UrlFetchError(f"Not a web page (content type '{ctype}').")
                data = bytearray()
                async for chunk in resp.aiter_bytes():
                    data += chunk
                    if len(data) > s.url_fetch_max_bytes:
                        raise UrlFetchError("The web page is larger than the size limit.")
                return bytes(data), url
    raise UrlFetchError("Too many redirects.")
