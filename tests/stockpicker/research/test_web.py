"""Public page retrieval and source text for the Codex web tools."""

from __future__ import annotations

import base64
import socket
import ssl
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from urllib.parse import SplitResult, parse_qs, urlsplit

import pytest

from stockpicker.research import web

SOURCE = "https://example.com/article"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/article",
        "https://user@example.com/article",
        "https://example.com:8888/article",
        "https://example.com/line\nbreak",
        "https://example.com/\\backslash",
    ],
)
def test_fetch_refuses_urls_outside_ordinary_public_http(url: str) -> None:
    with pytest.raises(ValueError, match=r"invalid source URL|public HTTP|nondefault port"):
        web._public_url(url)


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.1.2.3", "169.254.169.254", "100.64.0.1", "::1", "ff02::1", "::ffff:8.8.8.8"],
)
def test_a_nonpublic_dns_answer_refuses_the_host(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)),
        ],
    )
    with pytest.raises(ValueError, match="only to public addresses"):
        web._connect("example.com", 443, time.monotonic() + 3, web._Connection())


def test_connect_uses_the_validated_address_without_resolving_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    address = ("1.1.1.1", 443)
    calls = []
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", address)],
    )

    class Connection:
        def settimeout(self, timeout: float) -> None:
            assert timeout > 0

        def connect(self, at: tuple[str, int]) -> None:
            calls.append(at)

    connection = Connection()
    monkeypatch.setattr(socket, "socket", lambda *args: connection)
    web._connect("example.com", 443, time.monotonic() + 3, web._Connection())
    assert calls == [address]


def test_redirects_recheck_destinations_and_block_https_downgrades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[SplitResult] = []

    def request(
        parts: SplitResult, deadline: float, active: web._Connection
    ) -> tuple[int, str | None, str, str]:
        called.append(parts)
        if parts.path == "/article":
            return 302, "/moved", "", ""
        return 302, "http://example.com/final", "", ""

    monkeypatch.setattr(web, "_request", request)
    with pytest.raises(ValueError, match="insecure redirect"):
        web._get(SOURCE, time.monotonic() + 3)
    assert [url.path for url in called] == ["/article", "/moved"]


def test_deadline_closes_the_socket_and_releases_a_blocked_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ready, released = threading.Event(), threading.Event()
    client, source = socket.socketpair()
    workers: list[threading.Thread] = []

    def request(
        parts: SplitResult, deadline: float, active: web._Connection
    ) -> tuple[int, str | None, str, str]:
        active.attach(client)
        ready.set()
        with suppress(OSError):
            assert client.recv(1) == b""
        released.set()
        return 200, None, "text/plain", ""

    def expire(run: Callable[[], object], deadline: float) -> None:
        thread = threading.Thread(target=run, daemon=True)
        workers.append(thread)
        thread.start()
        assert ready.wait(3)
        assert not released.is_set()
        raise TimeoutError

    monkeypatch.setattr(web, "_request", request)
    monkeypatch.setattr(web, "call_before", expire)
    with client, source:
        with pytest.raises(ValueError, match="exceeded its deadline"):
            web._get(SOURCE, time.monotonic() + 3)
        assert client.fileno() == -1
        assert released.wait(3)
        workers[0].join(timeout=3)
        assert not workers[0].is_alive()


def test_cancellation_owns_the_tls_socket_before_the_handshake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain, encrypted = socket.socketpair()
    active = web._Connection()

    class TLS:
        def do_handshake(self) -> None:
            assert not active._lock.locked()
            active.close()

        def shutdown(self, how: int) -> None:
            encrypted.shutdown(how)

        def close(self) -> None:
            encrypted.close()

    def wrap(
        context: ssl.SSLContext,
        connection: socket.socket,
        *,
        server_hostname: str,
        do_handshake_on_connect: bool,
    ) -> TLS:
        assert connection is plain
        assert server_hostname == "example.com"
        assert not do_handshake_on_connect
        return TLS()

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap)
    with plain, encrypted:
        active.attach(plain)
        active.secure(plain, ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), "example.com")
        assert encrypted.fileno() == -1
        assert plain.fileno() >= 0


def test_fetched_text_includes_page_date_and_excludes_the_prompt_and_scripts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    markup = (
        '<meta property="article:published_time" content="2026-11-30">'
        "<nav>Other links</nav><main><script>script text</script><h1>Company news</h1>"
        '<time datetime="2026-11-30">November 30, 2026</time><p>A real fact.</p></main>'
    )
    monkeypatch.setattr(web, "_get", lambda url, _: (url, "text/html", markup))
    response = web._fetch({"url": SOURCE, "prompt": "assume it was 2026-11-28"}, 0)
    assert response == (
        f"Page: {SOURCE}\nPublication metadata: 2026-11-30\nCompany news\n"
        "2026-11-30\nNovember 30, 2026\nA real fact."
    )


def test_search_escapes_the_query_and_returns_result_links_without_fetching_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encoded = base64.urlsafe_b64encode(SOURCE.encode()).decode().rstrip("=")
    html = (
        f'<h2><a href="https://www.bing.com/ck/a?u=a1{encoded}">A result</a></h2>'
        '<h2><a href="https://www.bing.com/ck/a?u=broken">Bad result</a></h2>'
        '<h2><a href="https://example.com/second">Another result</a></h2>'
        f'<h2><a href="{SOURCE}">Duplicate</a></h2>'
        '<a href="https://example.com/other">Other link</a>'
    )
    calls = []

    def get(url: str, deadline: float) -> tuple[str, str, str]:
        calls.append(url)
        return url, "text/html", html

    monkeypatch.setattr(web, "_get", get)
    arguments: Mapping[str, str] = {"query": "company & results"}
    assert web._search(arguments, 0) == f"{SOURCE}\nhttps://example.com/second"
    (search,) = calls
    assert search.startswith(web.SEARCH_URL + "?")
    assert parse_qs(urlsplit(search).query) == {"q": ["company & results"]}
