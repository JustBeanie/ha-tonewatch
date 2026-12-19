"""Call transcript and archive status events and attributes."""

from __future__ import annotations

import copy
import json
import logging
from datetime import timedelta
from typing import Any

import pytest
from homeassistant.components.recorder.history import state_changes_during_period
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from custom_components.tonewatch import api
from custom_components.tonewatch.call_data import ELLIPSIS, truncate_for_attribute
from custom_components.tonewatch.const import (
    DOMAIN,
    EVENT_CALL_ARCHIVED,
    EVENT_CALL_TRANSCRIBED,
    MAX_TRACKED_CALLS,
    TRANSCRIPT_ATTRIBUTE_MAX_BYTES,
)

CALL_A = "33333333-3333-4333-8333-333333333333"
CALL_B = "44444444-4444-4444-8444-444444444444"
# Invented text; a real transcript can contain names and addresses.
PERSONAL_PHRASE = "fixture patient Quentin Example at 77 Imaginary Court"
# The recorder refuses state attributes above this size.
RECORDER_ATTRIBUTE_LIMIT = 16 * 1024


@pytest.fixture
def entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="call-data-entry",
        data={
            "host": "tonewatch.local",
            "port": 8099,
            "api_token": "fixture-token",
            "instance_id": "call-data-instance",
        },
    )


async def _setup(hass: Any, entry: MockConfigEntry, monkeypatch: Any) -> Any:
    state = {
        "tonesets": [{"id": "ems", "name": "EMS"}],
        "sources": [{"id": "north", "name": "North"}],
        "health": {},
        "events": [],
        "last_event": None,
        "by_type": {},
        "recording_events": {},
        "active_calls": {},
    }

    async def start(self: Any) -> None:
        self.latest_state = copy.deepcopy(state)
        self.async_set_updated_data(self.latest_state)

    monkeypatch.setattr(api.ToneWatchCoordinator, "async_start", start)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


def _state(hass: Any, domain: str, unique_id: str) -> Any:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


def _attributes_size(state: Any) -> int:
    return len(json.dumps(dict(state.attributes), ensure_ascii=False).encode("utf-8"))


def _transcribed(call_id: str, text: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": "call_transcribed",
        "data": {
            "call_id": call_id,
            "text": text,
            "engine": "wyoming",
            "model": "fixture-model",
            "language": "en",
            "created_at": "2026-12-01T10:00:05+00:00",
            "source_id": "north",
            "test": False,
            "drill": True,
            **extra,
        },
    }


def _archived(call_id: str, target_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": "call_archived",
        "data": {
            "call_id": call_id,
            "target_id": target_id,
            "target_name": f"{target_id.title()} bucket",
            "target_type": "s3",
            "object_key": f"calls/2026/12/01/{call_id}.mp3",
            "bytes_uploaded": 12345,
            "retention": "forever",
            "archived_at": "2026-12-01T10:05:00+00:00",
            **extra,
        },
    }


async def _detect(coordinator: Any, call_id: str) -> None:
    await coordinator._handle_message(
        {
            "type": "ToneDetected",
            "data": {"call_id": call_id, "toneset_id": "ems", "source_id": "north"},
        }
    )


async def test_a_transcript_updates_entities_and_fires_full_text(
    hass: Any, entry: MockConfigEntry, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    coordinator = await _setup(hass, entry, monkeypatch)
    received: list[Any] = []
    hass.bus.async_listen(EVENT_CALL_TRANSCRIBED, received.append)
    await _detect(coordinator, CALL_A)
    await hass.async_block_till_done()

    text = f"Medic 4 respond to {PERSONAL_PHRASE}."
    await coordinator._handle_message(_transcribed(CALL_A, text, unknown_field="ignored"))
    await hass.async_block_till_done()

    assert len(received) == 1
    assert received[0].data == {
        "call_id": CALL_A,
        "text": text,
        "engine": "wyoming",
        "model": "fixture-model",
        "language": "en",
        "created_at": "2026-12-01T10:00:05+00:00",
        "source_id": "north",
        "test": False,
        "drill": True,
    }
    activity = _state(hass, "event", "call-data-instance_activity_call_transcribed")
    assert activity.attributes["event_type"] == "call_transcribed"
    assert activity.attributes["call_id"] == CALL_A
    assert activity.attributes["transcript"] == text
    assert activity.attributes["transcript_truncated"] is False
    assert activity.attributes["engine"] == "wyoming"
    assert activity.attributes["language"] == "en"
    assert "text" not in activity.attributes
    assert "unknown_field" not in activity.attributes
    tone_set = _state(hass, "event", "call-data-instance_event_ems")
    assert tone_set.attributes["call_id"] == CALL_A
    assert tone_set.attributes["transcript"] == text
    assert tone_set.attributes["transcript_truncated"] is False

    # The same message again does not fire the entity event a second time.
    first_fired = activity.state
    coordinator.async_set_updated_data(coordinator.latest_state)
    await hass.async_block_till_done()
    assert _state(hass, "event", "call-data-instance_activity_call_transcribed").state == (
        first_fired
    )
    assert PERSONAL_PHRASE not in caplog.text


async def test_a_long_transcript_is_truncated_in_attributes_only(
    hass: Any, entry: MockConfigEntry, monkeypatch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    coordinator = await _setup(hass, entry, monkeypatch)
    received: list[Any] = []
    hass.bus.async_listen(EVENT_CALL_TRANSCRIBED, received.append)
    await _detect(coordinator, CALL_A)
    # Multi-byte characters and newlines grow when encoded, so the limit counts bytes.
    text = (f"{PERSONAL_PHRASE} é\n" * 2000) + "END-OF-TRANSCRIPT"
    assert len(text.encode("utf-8")) > 4 * RECORDER_ATTRIBUTE_LIMIT

    await coordinator._handle_message(_transcribed(CALL_A, text))
    await hass.async_block_till_done()

    assert received[0].data["text"] == text
    for unique_id in (
        "call-data-instance_activity_call_transcribed",
        "call-data-instance_event_ems",
    ):
        state = _state(hass, "event", unique_id)
        shortened = state.attributes["transcript"]
        assert state.attributes["transcript_truncated"] is True
        assert shortened.endswith(ELLIPSIS)
        assert text.startswith(shortened.removesuffix(ELLIPSIS))
        assert "END-OF-TRANSCRIPT" not in shortened
        assert len(json.dumps(shortened, ensure_ascii=False).encode("utf-8")) <= (
            TRANSCRIPT_ATTRIBUTE_MAX_BYTES
        )
        assert _attributes_size(state) < RECORDER_ATTRIBUTE_LIMIT
    assert PERSONAL_PHRASE not in caplog.text


def test_a_truncation_helper_edges() -> None:
    assert truncate_for_attribute(None) == (None, False)
    assert truncate_for_attribute("short", max_bytes=64) == ("short", False)
    shortened, truncated = truncate_for_attribute("x" * 100, max_bytes=20)
    assert truncated is True
    assert shortened == "x" * (20 - 2 - len(ELLIPSIS.encode("utf-8"))) + ELLIPSIS


async def test_a_transcript_without_call_id_is_ignored(
    hass: Any, entry: MockConfigEntry, monkeypatch: Any
) -> None:
    coordinator = await _setup(hass, entry, monkeypatch)
    received: list[Any] = []
    hass.bus.async_listen(EVENT_CALL_TRANSCRIBED, received.append)
    await coordinator._handle_message({"type": "call_transcribed", "data": {"text": "orphan"}})
    await hass.async_block_till_done()
    assert received == []
    assert coordinator.latest_state["transcripts"] == {}
    activity = _state(hass, "event", "call-data-instance_activity_call_transcribed")
    assert activity.attributes.get("event_type") is None


async def test_b_archive_status_accumulates_per_target(
    hass: Any, entry: MockConfigEntry, monkeypatch: Any
) -> None:
    coordinator = await _setup(hass, entry, monkeypatch)
    received: list[Any] = []
    hass.bus.async_listen(EVENT_CALL_ARCHIVED, received.append)
    await _detect(coordinator, CALL_A)

    await coordinator._handle_message(_archived(CALL_A, "primary", unexpected="dropped"))
    await hass.async_block_till_done()
    primary = {
        "target_id": "primary",
        "target_name": "Primary bucket",
        "target_type": "s3",
        "object_key": f"calls/2026/12/01/{CALL_A}.mp3",
        "bytes_uploaded": 12345,
        "retention": "forever",
        "archived_at": "2026-12-01T10:05:00+00:00",
    }
    assert received[0].data == {"call_id": CALL_A, **primary, "archive": [primary]}
    activity = _state(hass, "event", "call-data-instance_activity_call_archived")
    assert activity.attributes["event_type"] == "call_archived"
    assert activity.attributes["target_name"] == "Primary bucket"
    assert activity.attributes["archive"] == [primary]
    assert "unexpected" not in activity.attributes

    await coordinator._handle_message(
        _archived(
            CALL_A,
            "offsite",
            target_type="webdav",
            retention="90d",
            archived_at="2026-12-01T10:06:00+00:00",
        )
    )
    await hass.async_block_till_done()
    offsite = {
        **primary,
        "target_id": "offsite",
        "target_name": "Offsite bucket",
        "target_type": "webdav",
        "retention": "90d",
        "archived_at": "2026-12-01T10:06:00+00:00",
    }
    assert received[1].data["archive"] == [primary, offsite]
    activity = _state(hass, "event", "call-data-instance_activity_call_archived")
    assert activity.attributes["target_id"] == "offsite"
    assert activity.attributes["archive"] == [primary, offsite]
    tone_set = _state(hass, "event", "call-data-instance_event_ems")
    assert tone_set.attributes["archive"] == [primary, offsite]

    # A repeat upload to the same target replaces its status instead of adding a row.
    await coordinator._handle_message(
        _archived(CALL_A, "primary", archived_at="2026-12-02T00:00:00+00:00")
    )
    await hass.async_block_till_done()
    archive = _state(hass, "event", "call-data-instance_activity_call_archived").attributes[
        "archive"
    ]
    assert [item["target_id"] for item in archive] == ["primary", "offsite"]
    assert archive[0]["archived_at"] == "2026-12-02T00:00:00+00:00"

    # Another call's archive status does not leak into this call's tone set entity.
    await coordinator._handle_message(_archived(CALL_B, "primary"))
    await hass.async_block_till_done()
    assert len(_state(hass, "event", "call-data-instance_event_ems").attributes["archive"]) == 2


async def test_b_archive_without_target_is_ignored_and_calls_are_bounded(
    hass: Any, entry: MockConfigEntry, monkeypatch: Any
) -> None:
    coordinator = await _setup(hass, entry, monkeypatch)
    received: list[Any] = []
    hass.bus.async_listen(EVENT_CALL_ARCHIVED, received.append)
    await coordinator._handle_message({"type": "call_archived", "data": {"call_id": CALL_A}})
    await hass.async_block_till_done()
    assert received == []
    activity = _state(hass, "event", "call-data-instance_activity_call_archived")
    assert activity.attributes.get("event_type") is None
    for index in range(MAX_TRACKED_CALLS + 5):
        await coordinator._handle_message(_archived(f"call-{index}", "primary"))
        await coordinator._handle_message(_transcribed(f"call-{index}", "short"))
    await hass.async_block_till_done()
    archives = coordinator.latest_state["archives"]
    transcripts = coordinator.latest_state["transcripts"]
    assert len(archives) == len(transcripts) == MAX_TRACKED_CALLS
    assert "call-0" not in archives
    assert f"call-{MAX_TRACKED_CALLS + 4}" in transcripts


def _unrecorded(state: Any) -> frozenset[str]:
    """Return the attributes Home Assistant tells the recorder to leave out."""
    assert state.state_info is not None
    return frozenset(state.state_info["unrecorded_attributes"])


async def test_a_transcript_attributes_are_not_recorded(
    recorder_mock: Any, hass: Any, entry: MockConfigEntry, monkeypatch: Any
) -> None:
    """Transcripts can contain names and addresses, so they stay out of history."""
    coordinator = await _setup(hass, entry, monkeypatch)
    await _detect(coordinator, CALL_A)
    await coordinator._handle_message(_transcribed(CALL_A, f"Respond to {PERSONAL_PHRASE}."))
    await hass.async_block_till_done()
    activity = _state(hass, "event", "call-data-instance_activity_call_transcribed")
    tone_set = _state(hass, "event", "call-data-instance_event_ems")
    for state in (activity, tone_set):
        assert PERSONAL_PHRASE in state.attributes["transcript"]
        assert "transcript" in _unrecorded(state)
        assert "transcript_truncated" not in _unrecorded(state)
    await async_wait_recording_done(hass)
    history = await recorder_mock.async_add_executor_job(
        state_changes_during_period,
        hass,
        dt_util.utcnow() - timedelta(hours=1),
        None,
        activity.entity_id,
    )
    recorded = history[activity.entity_id]
    assert recorded
    for state in recorded:
        assert "transcript" not in state.attributes
        assert PERSONAL_PHRASE not in json.dumps(dict(state.attributes))
    assert recorded[-1].attributes["call_id"] == CALL_A
