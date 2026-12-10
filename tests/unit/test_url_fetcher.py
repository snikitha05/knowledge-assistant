import httpx
import pytest

from app.core.config import Settings
from app.ingestion import url_fetcher
from app.ingestion.url_fetcher import UrlFetchError, fetch_url, filename_for_url

S = Settings(_env_file=None)
REAL_CLIENT = httpx.AsyncClient


def test_filename_for_url():
    assert filename_for_url("https://intranet.example.com/hr/policy?x=1") == (
        "web/intranet_example_com_hr_policy.html"
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8000/",
        "http://10.0.0.5/",
        "http://169.254.169.254/latest",
    ],
)
async def test_internal_addresses_blocked(url):
    with pytest.raises(UrlFetchError, match="internal address"):
        await fetch_url(url, S)


async def test_non_http_blocked():
    with pytest.raises(UrlFetchError):
        await fetch_url("ftp://example.com/file", S)


def _mock_client(monkeypatch, handler):
    def factory(*args, **kwargs):
        return REAL_CLIENT(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(url_fetcher.httpx, "AsyncClient", factory)

    async def ok(url, settings):
        return None

    monkeypatch.setattr(url_fetcher, "_check_host", ok)


async def test_fetch_html_and_follow_redirect(monkeypatch):
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(200, html="<html><h1>Hi</h1></html>")

    _mock_client(monkeypatch, handler)
    data, final = await fetch_url("https://example.com/old", S)
    assert b"<h1>Hi</h1>" in data
    assert final == "https://example.com/new"


async def test_non_html_and_oversized_rejected(monkeypatch):
    _mock_client(
        monkeypatch,
        lambda r: httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"}),
    )
    with pytest.raises(UrlFetchError, match="Not a web page"):
        await fetch_url("https://example.com/a", S)

    small = S.model_copy(update={"url_fetch_max_bytes": 10})
    _mock_client(monkeypatch, lambda r: httpx.Response(200, html="<p>" + "x" * 100 + "</p>"))
    with pytest.raises(UrlFetchError, match="size limit"):
        await fetch_url("https://example.com/a", small)
