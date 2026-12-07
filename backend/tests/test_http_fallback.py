"""An unreachable source during a refresh serves the cached copy; a 4xx never does (D-074)."""

import json
import urllib.error

import pytest

from corridor.ingest import http


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch):
    monkeypatch.setattr(http, "RETRY_WAIT_S", 0)


def _cache(monkeypatch, tmp_path, url, body):
    monkeypatch.setattr(http, "RAW_DIR", tmp_path)
    path = http._cache_path("src", url)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(body))
    return path


def test_refresh_falls_back_to_cache_when_the_source_is_unreachable(monkeypatch, tmp_path):
    url = "https://understat.com/getLeagueData/EPL/2026"
    _cache(monkeypatch, tmp_path, url, {"teams": "old"})

    def dns_down(*a, **k):
        raise urllib.error.URLError("nodename nor servname provided, or not known")

    monkeypatch.setattr(http.urllib.request, "urlopen", dns_down)
    assert http.fetch_json("src", url, refresh=True) == {"teams": "old"}


def test_refresh_raises_when_nothing_is_cached(monkeypatch, tmp_path):
    monkeypatch.setattr(http, "RAW_DIR", tmp_path)

    def dns_down(*a, **k):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(http.urllib.request, "urlopen", dns_down)
    with pytest.raises(urllib.error.URLError):
        http.fetch_json("src", "https://understat.com/x", refresh=True)


def test_a_client_error_is_never_masked_by_the_cache(monkeypatch, tmp_path):
    url = "https://understat.com/getLeagueData/EPL/2026"
    _cache(monkeypatch, tmp_path, url, {"teams": "old"})

    def not_found(*a, **k):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(http.urllib.request, "urlopen", not_found)
    with pytest.raises(urllib.error.HTTPError):
        http.fetch_json("src", url, refresh=True)


class _Resp:
    headers: dict = {}

    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_an_error_page_with_status_200_serves_the_cache_and_keeps_it(monkeypatch, tmp_path):
    url = "https://understat.com/getLeagueData/EPL/2026"
    path = _cache(monkeypatch, tmp_path, url, {"teams": "old"})
    page = b"<!DOCTYPE html><html><title>Understat.com</title></html>"
    monkeypatch.setattr(http.urllib.request, "urlopen", lambda *a, **k: _Resp(page))
    assert http.fetch_json("src", url, refresh=True) == {"teams": "old"}
    assert json.loads(path.read_text()) == {"teams": "old"}


def test_an_error_page_with_nothing_cached_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(http, "RAW_DIR", tmp_path)
    monkeypatch.setattr(http.urllib.request, "urlopen", lambda *a, **k: _Resp(b"<html>"))
    with pytest.raises(ValueError):
        http.fetch_json("src", "https://understat.com/x", refresh=True)


class _Resp:
    def __init__(self, body):
        self.body, self.headers = body, {}

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_fotmob_reads_the_data_embedded_in_the_public_page(monkeypatch, tmp_path):
    """D-088: the match page is requested, its data is cached under the old feed's name."""
    from corridor.ingest import fotmob

    monkeypatch.setattr(http, "RAW_DIR", tmp_path)
    monkeypatch.setattr(http, "MIN_INTERVAL_S", 0)
    props = {"general": {"matchId": "7"}, "content": {"stats": {}}, "appFallback": {"big": 1}}
    page = (
        b'<html><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps({"props": {"pageProps": props}}).encode()
        + b"</script></html>"
    )
    asked = []

    def urlopen(req, timeout):
        asked.append(req.full_url)
        return _Resp(page)

    monkeypatch.setattr(http.urllib.request, "urlopen", urlopen)
    want = {"general": {"matchId": "7"}, "content": {"stats": {}}}
    assert fotmob.match_details(7) == want
    assert asked == ["https://www.fotmob.com/match/7"]
    cached = http._cache_path("fotmob", "https://www.fotmob.com/api/data/matchDetails?matchId=7")
    assert json.loads(cached.read_text()) == want
    assert fotmob.match_details(7) == want and len(asked) == 1  # second read: the cache


def test_fotmob_page_without_data_keeps_the_cached_copy(monkeypatch, tmp_path):
    from corridor.ingest import fotmob

    url = "https://www.fotmob.com/api/data/leagues?id=47&season=2026/2027"
    monkeypatch.setattr(http, "RAW_DIR", tmp_path)
    monkeypatch.setattr(http, "MIN_INTERVAL_S", 0)
    path = http._cache_path("fotmob", url)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"fixtures": {"allMatches": ["old"]}}))
    monkeypatch.setattr(http.urllib.request, "urlopen", lambda req, timeout: _Resp(b"<html/>"))
    assert fotmob.league_matches("2026/2027") == ["old"]
    assert json.loads(path.read_text()) == {"fixtures": {"allMatches": ["old"]}}


def test_a_timeout_is_retried_before_giving_up(monkeypatch, tmp_path):
    monkeypatch.setattr(http, "RAW_DIR", tmp_path)
    monkeypatch.setattr(http, "MIN_INTERVAL_S", 0)
    monkeypatch.setattr(http, "RETRY_WAIT_S", 0)
    calls = []

    def flaky(req, timeout):
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError("The read operation timed out")
        return _Resp(b'{"ok": 1}')

    monkeypatch.setattr(http.urllib.request, "urlopen", flaky)
    assert http.fetch_json("src", "https://example.org/x") == {"ok": 1}
    assert len(calls) == 3


def test_a_4xx_is_not_retried(monkeypatch, tmp_path):
    monkeypatch.setattr(http, "RAW_DIR", tmp_path)
    monkeypatch.setattr(http, "RETRY_WAIT_S", 0)
    calls = []

    def unauthorised(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(http.urllib.request, "urlopen", unauthorised)
    with pytest.raises(urllib.error.HTTPError):
        http.fetch_json("src", "https://example.org/y")
    assert len(calls) == 1
