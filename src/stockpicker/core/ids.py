"""Content IDs: one function names every stored input of the pipeline.

An ID is a readable name, a hyphen and the first `HASH_LENGTH` hex digits of
the SHA-256 of the content, such as `starter-3f2a91c0`. Content is a JSON object
hashed as canonical JSON (`stockpicker.core.records.encode_json`), so equal
content gives the same ID whatever the key order; raw bytes are hashed as they
are. A stage finds its output by the inputs that key it, never by guessing an
ID, so the ID only has to name the content.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

from stockpicker.core.records import encode_json

HASH_LENGTH = 8
NAME = re.compile(r"[a-z][a-z0-9-]{0,47}")
"""A readable name: lower-case letters, digits and -, starting with a letter."""
CONTENT_ID = re.compile(rf"(?P<name>{NAME.pattern})-(?P<hash>[0-9a-f]{{{HASH_LENGTH}}})")


def digest(content: Mapping[str, Any] | bytes) -> str:
    """The full SHA-256 hex digest of the content: canonical JSON, or the bytes as given."""
    raw = content if isinstance(content, bytes) else encode_json(content).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def content_id(name: str, content: Mapping[str, Any] | bytes) -> str:
    """The ID of `content` under a readable name; a name `NAME` does not match raises."""
    if not NAME.fullmatch(name):
        raise ValueError(f"an ID name is lower-case letters, digits and -, got {name!r}")
    return f"{name}-{digest(content)[:HASH_LENGTH]}"
