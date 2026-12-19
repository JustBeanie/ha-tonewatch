"""ToneWatch actions."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.media_player import async_process_play_media_url
from homeassistant.components.media_source import Unresolvable
from homeassistant.components.media_source.models import MediaSourceItem
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, SOURCE_ID_PATTERN
from .media_source import ToneWatchMediaSource

SERVICE_PLAY_LIVE = "play_live"
ATTR_SOURCE_ID = "source_id"
ATTR_MEDIA_PLAYER = "media_player"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
# Home Assistant types service schemas as probatio schemas and aliases voluptuous to
# probatio at runtime; Any keeps one definition valid on every supported version.
PLAY_LIVE_SCHEMA: Any = vol.Schema(
    {
        # Source ids become a path segment of ToneWatch API requests.
        vol.Required(ATTR_SOURCE_ID): vol.All(cv.string, vol.Match(SOURCE_ID_PATTERN)),
        vol.Required(ATTR_MEDIA_PLAYER): cv.entity_domain("media_player"),
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def _coordinator_for(hass: HomeAssistant, source_id: str, entry_id: str | None) -> Any:
    """Pick the ToneWatch instance that owns a source."""
    coordinators = {
        key: value for key, value in hass.data.get(DOMAIN, {}).items() if hasattr(value, "entry")
    }
    if entry_id is not None:
        if entry_id not in coordinators:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="instance_not_loaded",
                translation_placeholders={"config_entry_id": entry_id},
            )
        return coordinators[entry_id]
    if len(coordinators) == 1:
        return next(iter(coordinators.values()))
    owners = [
        coordinator
        for coordinator in coordinators.values()
        if any(
            isinstance(source, dict) and str(source.get("id")) == source_id
            for source in coordinator.latest_state.get("configured_sources", [])
        )
    ]
    if len(owners) == 1:
        return owners[0]
    if not owners:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="live_source_unavailable",
            translation_placeholders={"source_id": source_id},
        )
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="instance_ambiguous",
        translation_placeholders={"source_id": source_id},
    )


async def async_handle_play_live(hass: HomeAssistant, call: ServiceCall) -> None:
    """Play a ToneWatch source live through the Home Assistant proxy."""
    source_id = str(call.data[ATTR_SOURCE_ID])
    coordinator = _coordinator_for(hass, source_id, call.data.get(ATTR_CONFIG_ENTRY_ID))
    try:
        resolved = await ToneWatchMediaSource(hass).async_resolve_media(
            MediaSourceItem(hass, DOMAIN, f"live/{coordinator.entry.entry_id}/{source_id}", None)
        )
    except Unresolvable as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="live_source_unavailable",
            translation_placeholders={"source_id": source_id},
        ) from err
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": call.data[ATTR_MEDIA_PLAYER],
            # A path-scoped Home Assistant signature lets the player reach the proxy.
            # The ToneWatch signed URL is minted later, on the server, per playback.
            "media_content_id": async_process_play_media_url(hass, resolved.url),
            "media_content_type": resolved.mime_type,
        },
        blocking=True,
    )


def async_register(hass: HomeAssistant) -> None:
    """Register ToneWatch actions once."""
    if hass.services.has_service(DOMAIN, SERVICE_PLAY_LIVE):
        return

    async def handle(call: ServiceCall) -> None:
        await async_handle_play_live(hass, call)

    hass.services.async_register(DOMAIN, SERVICE_PLAY_LIVE, handle, schema=PLAY_LIVE_SCHEMA)
