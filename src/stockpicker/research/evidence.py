"""The evidence a research session recorded: what its own web fetches returned.

A researcher's stream-json events hold each web fetch it made, with its URL, and
the fetch tool's result (`stockpicker.research.toolcalls`). The tool wrote that
result, not the researcher, so the reviewer may judge a cited source on it.
`recorded` keeps, for each URL the session fetched, the text of its last fetch
whose result was not an error and not empty, cut to `CAP` characters with
`CUT` appended. A URL whose every fetch failed has no record. As record data,
in the order each URL was first fetched:

    [{"url": "<the URL as fetched>", "text": "<the fetch tool's result>"}]

A cited URL matches a fetched one when both normalise alike (`normalise`): the
scheme (`http` or `https`), case of the host, a leading `www.`, a default port, a
trailing slash and a fragment do not matter; the path and query do.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from stockpicker.research.toolcalls import FETCH, tool_calls

CAP = 3000
"""The most characters of one fetch result kept."""
CUT = " [cut]"


def recorded(events: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """The session's fetch results, one per URL, as record data (module docstring)."""
    order: dict[str, None] = {}
    found: dict[str, dict[str, str]] = {}
    for call in tool_calls(events):
        url = call.input.get("url")
        if call.name != FETCH or not isinstance(url, str) or not url.strip():
            continue
        key = normalise(url)
        order.setdefault(key)
        if not call.error and call.result is not None and call.result.strip():
            found[key] = {"url": url.strip(), "text": _capped(call.result.strip())}
    return [found[key] for key in order if key in found]


class Records:
    """Recorded fetch results, found by the URL an item cites."""

    def __init__(self, rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self._text = {normalise(str(row["url"])): str(row["text"]) for row in rows}

    def of(self, url: str) -> str | None:
        """The recorded result for a cited URL, or None if it has none."""
        return self._text.get(normalise(url))


def normalise(url: str) -> str:
    """The form two URLs that name the same page share (module docstring)."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return url.strip()
    host = (parts.hostname or "").removeprefix("www.")
    if port is not None and port not in (80, 443):
        host = f"{host}:{port}"
    path = parts.path.rstrip("/")
    query = f"?{parts.query}" if parts.query else ""
    return f"{host}{path}{query}"


def _capped(text: str) -> str:
    return text if len(text) <= CAP else text[:CAP] + CUT
