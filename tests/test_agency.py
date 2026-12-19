"""Agency fields on call events and agency geo_location entities."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.tonewatch import api
from custom_components.tonewatch.agency import agency_fields, agency_location
from custom_components.tonewatch.const import DOMAIN

ADDRESS = "4821 Fixture Lane"
CALL_A = "11111111-1111-4111-8111-111111111111"
CALL_B = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="agency-entry",
        data={
            "host": "tonewatch.local",
            "port": 8099,
            "api_token": "fixture-token",
            "instance_id": "agency-instance",
        },
    )


def _state() -> dict[str, Any]:
    return {
        "tonesets": [{"id": "ems", "name": "EMS"}, {"id": "fire", "name": "Fire"}],
        "sources": [{"id": "north", "name": "North"}],
        "health": {},
        "events": [],
        "last_event": None,
        "by_type": {},
        "recording_events": {},
        "active_calls": {},
    }


async def _setup(hass: Any, entry: MockConfigEntry, monkeypatch: Any) -> Any:
    state = _state()

    async def start(self: Any) -> None:
        # Each setup starts from a fresh app state, as a real reconnect would.
        self.latest_state = copy.deepcopy(state)
        self.async_set_updated_data(self.latest_state)

    monkeypatch.setattr(api.ToneWatchCoordinator, "async_start", start)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


def _detected(call_id: str, toneset_id: str, agency: dict[str, Any] | None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "call_id": call_id,
        "toneset_id": toneset_id,
        "source_id": "north",
        "detected_at": "2026-12-01T10:00:00+00:00",
        "test": False,
        "drill": False,
        "agency": agency,
    }
    return {"type": "ToneDetected", "data": data}


# The shape ToneWatch's agency lookup puts on ToneDetected, plus a stray address that a
# future payload might carry. It must never reach Home Assistant.
METRO = {
    "id": "metro",
    "name": "Metro Fire",
    "short_name": "MF",
    "kind": "fire",
    "lat": 40.0,
    "lon": -105.0,
    "address": {"street": ADDRESS},
}
COUNTY = {
    "id": "county",
    "name": "County EMS",
    "short_name": "CE",
    "kind": "ems",
    "lat": 40.1,
    "lon": -105.1,
}


def _geo_states(hass: Any) -> list[Any]:
    return [state for state in hass.states.async_all() if state.domain == "geo_location"]


def _geo_registry(hass: Any, entry: MockConfigEntry) -> list[Any]:
    registry = er.async_get(hass)
    return [
        item
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
        if item.domain == "geo_location"
    ]


def test_agency_helpers_keep_only_known_fields() -> None:
    assert agency_fields(None) == {}
    assert agency_fields({"id": "metro", "name": "", "kind": None}) == {"agency_id": "metro"}
    assert agency_location({"id": "metro", "lat": 40.0}) is None
    assert agency_location({"id": "metro", "lat": True, "lon": 1.0}) is None
    assert agency_location({"id": "metro", "lat": 91.0, "lon": 1.0}) is None
    assert agency_location({"id": "metro", "lat": float("nan"), "lon": 1.0}) is None
    assert agency_location({"name": "No id", "lat": 1.0, "lon": 1.0}) is None
    assert agency_location(METRO) == {
        "agency_id": "metro",
        "agency_name": "Metro Fire",
        "agency_kind": "fire",
        "latitude": 40.0,
        "longitude": -105.0,
    }


async def test_d_agency_fields_absent_when_call_has_no_agency(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = await _setup(hass, entry, monkeypatch)
    received: list[Any] = []
    hass.bus.async_listen("tonewatch_detected", received.append)
    await coordinator._handle_message(_detected(CALL_A, "ems", None))
    await hass.async_block_till_done()
    assert len(received) == 1
    assert not {"agency_id", "agency_name", "agency_kind"} & set(received[0].data)
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("event", DOMAIN, "agency-instance_event_ems")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "pre_alert"
    assert not {"agency_id", "agency_name", "agency_kind"} & set(state.attributes)
    assert "None" not in list(received[0].data.values())
    assert "None" not in list(state.attributes.values())
    assert _geo_states(hass) == []


async def test_e_geo_location_per_active_call_uses_agency_point_only(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hass.config.async_update(latitude=40.0, longitude=-105.0)
    coordinator = await _setup(hass, entry, monkeypatch)
    await coordinator._handle_message(_detected(CALL_A, "fire", METRO))
    # A second tone set in the same call does not add a second entity.
    await coordinator._handle_message(_detected(CALL_A, "ems", COUNTY))
    await coordinator._handle_message(_detected(CALL_B, "ems", COUNTY))
    await coordinator._handle_message(
        {
            "type": "call_enriched",
            "data": {
                "call_id": CALL_A,
                "matched_at": "2026-12-01T10:00:05+00:00",
                "incident": {"type": "Structure fire", "address": ADDRESS},
            },
        }
    )
    await hass.async_block_till_done()
    states = {state.attributes["call_id"]: state for state in _geo_states(hass)}
    assert set(states) == {CALL_A, CALL_B}
    metro = states[CALL_A]
    assert metro.attributes["source"] == DOMAIN
    assert metro.attributes["agency_id"] == "metro"
    assert metro.attributes["agency_name"] == "Metro Fire"
    assert metro.attributes["agency_kind"] == "fire"
    assert metro.attributes["latitude"] == 40.0
    assert metro.attributes["longitude"] == -105.0
    assert metro.attributes["source_id"] == "north"
    assert float(metro.state) == 0.0
    assert metro.attributes["unit_of_measurement"] == "km"
    assert float(states[CALL_B].state) > 0
    assert "Metro Fire" in metro.name
    assert ADDRESS not in str(metro.as_dict())
    assert "short_name" not in metro.attributes
    assert len(_geo_registry(hass, entry)) == 2

    await coordinator._handle_message(
        {"type": "CallClosed", "data": {"call_id": CALL_A, "status": "closed"}}
    )
    await hass.async_block_till_done()
    remaining = _geo_states(hass)
    assert [state.attributes["call_id"] for state in remaining] == [CALL_B]
    assert hass.states.get(metro.entity_id) is None
    assert [item.entity_id for item in _geo_registry(hass, entry)] == [remaining[0].entity_id]

    await coordinator._handle_message(
        {"type": "CallClosed", "data": {"call_id": CALL_B, "status": "closed"}}
    )
    await hass.async_block_till_done()
    assert _geo_states(hass) == []
    assert _geo_registry(hass, entry) == []


async def test_e_no_geo_location_without_agency_coordinates(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = await _setup(hass, entry, monkeypatch)
    await coordinator._handle_message(
        _detected(CALL_A, "ems", {"id": "metro", "name": "Metro Fire", "kind": "fire"})
    )
    await hass.async_block_till_done()
    assert _geo_states(hass) == []


async def test_disconnect_clears_untrackable_calls(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = await _setup(hass, entry, monkeypatch)
    await coordinator._handle_message(_detected(CALL_A, "fire", METRO))
    await hass.async_block_till_done()
    assert len(_geo_states(hass)) == 1
    coordinator._mark_disconnected()
    await hass.async_block_till_done()
    assert _geo_states(hass) == []
    assert _geo_registry(hass, entry) == []


async def test_g_geo_location_removed_on_unload_and_stale_entries_purged(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = await _setup(hass, entry, monkeypatch)
    await coordinator._handle_message(_detected(CALL_A, "fire", METRO))
    await hass.async_block_till_done()
    assert len(_geo_states(hass)) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert _geo_states(hass) == []
    assert _geo_registry(hass, entry) == []

    # A shutdown during a call leaves a registry entry; setup removes it.
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "geo_location",
        DOMAIN,
        f"agency-instance_geo_location_{CALL_B}",
        config_entry=entry,
    )
    assert len(_geo_registry(hass, entry)) == 1
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _geo_registry(hass, entry) == []
    assert _geo_states(hass) == []
