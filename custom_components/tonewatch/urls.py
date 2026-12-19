"""URL construction helpers shared by ToneWatch runtime components."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from .const import SOURCE_ID_PATTERN

_SOURCE_ID = re.compile(SOURCE_ID_PATTERN)


def api_origin(host: str, port: int, *, ssl: bool = False) -> str:
    """Return the ToneWatch API origin, using HTTPS when the connection is encrypted."""
    formatted_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    scheme = "https" if ssl else "http"
    return f"{scheme}://{formatted_host}:{port}"


def is_source_id(value: Any) -> bool:
    """Return whether a value is a well-formed ToneWatch source id.

    The id becomes a path segment of API requests, so anything else, such as ``..``,
    is rejected before a request is built.
    """
    return isinstance(value, str) and _SOURCE_ID.fullmatch(value) is not None


def is_ascii_digits(value: Any) -> bool:
    """Return whether a value is a non-empty string of ASCII digits only."""
    return isinstance(value, str) and value.isascii() and value.isdigit()


def recording_url(base_url: str, value: Any) -> str | None:
    """Build a token-free absolute recording URL from an API value."""
    if value in (None, ""):
        return None
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return value
    path = str(value).lstrip("/")
    if not path.startswith("recordings/"):
        path = f"recordings/{path}"
    return urljoin(f"{base_url}/api/", path)
