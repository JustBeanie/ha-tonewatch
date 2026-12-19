"""The tonewatch.play_live action."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import aiohttp
import pytest
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.tonewatch import api, async_setup, media_source
from custom_components.tonewatch.const import DOMAIN

# Home Assistant's own http component still uses plain str application keys, which
# aiohttp 3.13+ reports with NotAppKeyWarning; the suite turns warnings into errors.
pytestmark = pytest.mark.filterwarnings("ignore::aiohttp.web_exceptions.NotAppKeyWarning")


class Head:
    def __init__(self, status: int) -> None:
        self.status = status

    async def __aenter__(self) -> Head:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


class Session:
    def __init__(self) -> None:
        self.statuses: dict[str, int] = {"north": 200}
        self.fail = False

    def head(self, url: str, **_kwargs: Any) -> Head:
        if self.fail:
            raise aiohttp.ClientConnectionError
        source_id = url.rsplit("/", 2)[-2]
        return Head(self.statuses.get(source_id, 404))


def _add(hass: Any, entry_id: str, sources: list[str]) -> Any:
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        data={"host": f"{entry_id}.local", "port": 8099, "api_token": "fixture-token"},
    )
    coordinator = api.ToneWatchCoordinator(hass, entry)
    coordinator.latest_state["configured_sources"] = [{"id": item} for item in sources]
    hass.data.setdefault(DOMAIN, {})[entry_id] = coordinator
    return coordinator


@pytest.fixture
async def played(hass: Any) -> list[dict[str, Any]]:
    assert await async_setup_component(hass, "http", {})
    await hass.config.async_update(internal_url="http://ha.local:8123")
    await async_setup(hass, {})
    calls: list[dict[str, Any]] = []

    async def play_media(call: Any) -> None:
        calls.append(dict(call.data))

    hass.services.async_register("media_player", "play_media", play_media)
    return calls


async def _play(hass: Any, source_id: str, **extra: Any) -> None:
    await hass.services.async_call(
        DOMAIN,
        "play_live",
        {"source_id": source_id, "media_player": "media_player.den", **extra},
        blocking=True,
    )


async def test_c_play_live_plays_the_proxied_url(
    hass: Any, played: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(hass, "service-entry", ["north"])
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: Session())
    await _play(hass, "north")
    assert len(played) == 1
    assert played[0]["entity_id"] == "media_player.den"
    assert played[0]["media_content_type"] == "audio/mpeg"
    url = urlsplit(played[0]["media_content_id"])
    assert (url.scheme, url.netloc, url.path) == (
        "http",
        "ha.local:8123",
        "/api/tonewatch/live/service-entry/north",
    )
    assert url.query.startswith("authSig=")
    assert "tonewatch.local" not in played[0]["media_content_id"]


@pytest.mark.parametrize("failure", ["unknown", "disabled", "upstream"])
async def test_c_play_live_raises_for_unknown_disabled_and_upstream_failure(
    hass: Any, played: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    _add(hass, "service-entry", ["north", "disabled"])
    session = Session()
    session.fail = failure == "upstream"
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: session)
    source_id = {"unknown": "unknown", "disabled": "disabled", "upstream": "north"}[failure]
    with pytest.raises(HomeAssistantError) as raised:
        await _play(hass, source_id)
    assert raised.value.translation_key == "live_source_unavailable"
    assert played == []


async def test_c_play_live_picks_the_instance_that_owns_the_source(
    hass: Any, played: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(hass, "first", ["north", "shared"])
    _add(hass, "second", ["south", "shared"])
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: Session())
    await _play(hass, "north")
    assert urlsplit(played[-1]["media_content_id"]).path == "/api/tonewatch/live/first/north"
    with pytest.raises(ServiceValidationError) as raised:
        await _play(hass, "shared")
    assert raised.value.translation_key == "instance_ambiguous"
    with pytest.raises(ServiceValidationError) as raised:
        await _play(hass, "nowhere")
    assert raised.value.translation_key == "live_source_unavailable"
    with pytest.raises(ServiceValidationError) as raised:
        await _play(hass, "north", config_entry_id="missing")
    assert raised.value.translation_key == "instance_not_loaded"
    session = Session()
    session.statuses["shared"] = 200
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: session)
    await _play(hass, "shared", config_entry_id="second")
    assert urlsplit(played[-1]["media_content_id"]).path == "/api/tonewatch/live/second/shared"


async def test_c_play_live_validates_media_player_and_registers_once(
    hass: Any, played: list[dict[str, Any]]
) -> None:
    await async_setup(hass, {})
    assert hass.services.has_service(DOMAIN, "play_live")
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "play_live",
            {"source_id": "north", "media_player": "light.kitchen"},
            blocking=True,
        )
    assert played == []


@pytest.mark.parametrize("source_id", ["..", ".", "North", "north/..", "-north"])
async def test_play_live_rejects_source_ids_that_are_not_slugs(
    hass: Any, played: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, source_id: str
) -> None:
    _add(hass, "service-entry", ["north"])
    session = Session()
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: session)
    with pytest.raises(vol.Invalid):
        await _play(hass, source_id)
    assert played == []
