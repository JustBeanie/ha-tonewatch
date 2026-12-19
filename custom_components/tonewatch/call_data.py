"""Shape ToneWatch transcript and archive messages for events and attributes."""

from __future__ import annotations

import json
from typing import Any

from .const import TRANSCRIPT_ATTRIBUTE_MAX_BYTES

# Fields of ToneWatch's ``call_transcribed`` WebSocket message. Anything else is ignored.
TRANSCRIPT_FIELDS = (
    "call_id",
    "text",
    "engine",
    "model",
    "language",
    "created_at",
    "source_id",
    "test",
    "drill",
)
# Per-target fields of ToneWatch's ``call_archived`` WebSocket message.
ARCHIVE_FIELDS = (
    "target_id",
    "target_name",
    "target_type",
    "object_key",
    "bytes_uploaded",
    "retention",
    "archived_at",
)
# Fields of a CAD incident that Home Assistant publishes by default. They identify and
# classify the incident without placing it: no address, cross streets, or narrative.
INCIDENT_FIELDS = (
    "feed_id",
    "incident_id",
    "agency",
    "type",
    "municipality",
    "received_at",
)
# Fields that locate the incident. They are published only when the user opts in.
INCIDENT_ADDRESS_FIELDS = ("address_clean", "cross_streets")
ELLIPSIS = "…"


def incident_fields(incident: Any, *, include_address: bool = False) -> dict[str, Any] | None:
    """Return the allowlisted fields of a CAD incident, or None when there is none.

    Any field ToneWatch adds later stays out until it is added here on purpose.
    """
    if not isinstance(incident, dict):
        return None
    keys = INCIDENT_FIELDS + (INCIDENT_ADDRESS_FIELDS if include_address else ())
    return {key: incident[key] for key in keys if key in incident}


def transcript_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Return the known transcript fields of a ``call_transcribed`` message."""
    return {key: data[key] for key in TRANSCRIPT_FIELDS if key in data}


def archive_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Return the known per-target fields of a ``call_archived`` message."""
    return {key: data[key] for key in ARCHIVE_FIELDS if key in data}


def _encoded_size(text: str) -> int:
    """Return the size of a string once encoded as JSON, as the recorder stores it."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8"))


def truncate_for_attribute(
    text: Any, max_bytes: int = TRANSCRIPT_ATTRIBUTE_MAX_BYTES
) -> tuple[str | None, bool]:
    """Shorten text so it fits in a state attribute, and report whether it was cut.

    The recorder refuses state attributes larger than 16 KiB, so a long transcript is
    cut to a prefix whose JSON encoding fits ``max_bytes`` and ends with an ellipsis.
    """
    if not isinstance(text, str):
        return None, False
    if _encoded_size(text) <= max_bytes:
        return text, False
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _encoded_size(text[:middle] + ELLIPSIS) <= max_bytes:
            low = middle
        else:
            high = middle - 1
    return text[:low] + ELLIPSIS, True


def transcript_attributes(transcript: dict[str, Any]) -> dict[str, Any]:
    """Return state attributes for a transcript, with the text kept under the size limit."""
    text, truncated = truncate_for_attribute(transcript.get("text"))
    return {"transcript": text, "transcript_truncated": truncated}
