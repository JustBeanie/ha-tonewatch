"""Agency fields carried by ToneWatch call events."""

from __future__ import annotations

import math
from typing import Any

# ToneWatch's call agency snapshot uses these keys; Home Assistant exposes them flat.
AGENCY_FIELDS = (("agency_id", "id"), ("agency_name", "name"), ("agency_kind", "kind"))


def agency_fields(agency: Any) -> dict[str, Any]:
    """Return flat agency attributes, omitting any value the call does not carry."""
    if not isinstance(agency, dict):
        return {}
    return {
        target: agency[source]
        for target, source in AGENCY_FIELDS
        if agency.get(source) not in (None, "")
    }


def _coordinate(value: Any, limit: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    if not math.isfinite(number) or abs(number) > limit:
        return None
    return number


def agency_location(agency: Any) -> dict[str, Any] | None:
    """Return the agency's own point and identity, or None when it has no coordinates.

    Only an allowlist of keys is copied, so nothing else from the payload, such as an
    incident address, can reach an entity.
    """
    if not isinstance(agency, dict) or agency.get("id") in (None, ""):
        return None
    latitude = _coordinate(agency.get("lat"), 90)
    longitude = _coordinate(agency.get("lon"), 180)
    if latitude is None or longitude is None:
        return None
    return {**agency_fields(agency), "latitude": latitude, "longitude": longitude}
