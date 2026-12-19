"""ToneWatch event entities."""

from __future__ import annotations

from typing import Any, cast

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .agency import agency_fields
from .api import ToneWatchCoordinator
from .call_data import archive_fields, incident_fields, transcript_attributes, transcript_fields
from .entity import ToneWatchEntity
from .urls import is_ascii_digits

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[dict[str, object]], async_add_entities: Any
) -> None:
    coordinator = cast("ToneWatchCoordinator", entry.runtime_data)
    known: set[str] = set()
    async_add_entities(
        [
            ToneWatchActivityEvent(coordinator, "tone_discovered"),
            ToneWatchCallEnrichedEvent(coordinator),
            ToneWatchTranscriptEvent(coordinator),
            ToneWatchArchiveEvent(coordinator),
        ]
    )

    def add_new() -> None:
        ids = {
            str(item["id"])
            for item in coordinator.latest_state.get("tonesets", [])
            if isinstance(item, dict) and item.get("id")
        }
        new = ids - known
        known.update(new)
        if new:
            async_add_entities([ToneWatchEvent(coordinator, item_id) for item_id in sorted(new)])

    entry.async_on_unload(coordinator.async_add_listener(add_new))
    add_new()


class ToneWatchEvent(ToneWatchEntity, EventEntity):
    """One event entity per tone set."""

    # Transcripts can contain names and addresses; keep them out of recorder history.
    _unrecorded_attributes = frozenset({"transcript"})

    def __init__(self, coordinator: ToneWatchCoordinator, item_id: str) -> None:
        super().__init__(coordinator, "event", item_id)
        self._attr_event_types = ["pre_alert", "recording_ready"]
        self._attr_translation_key = "tone_set_event"
        self._attr_translation_placeholders = {"name": self._toneset().get("name", item_id)}
        self._last_triggered: tuple[Any, Any, Any] | None = None

    def _handle_coordinator_update(self) -> None:
        data = self._event_data()
        event_type = self.coordinator.latest_state.get("last_event", {}).get("type")
        if event_type == "RecordingStored":
            data = self.coordinator.latest_state.get("recording_events", {}).get(self.item_id)
        else:
            data = self._event_data()
        if (
            data
            and (event_type == "RecordingStored" or str(data.get("toneset_id")) == self.item_id)
            and event_type in {"ToneDetected", "RecordingStored"}
            and (data.get("call_id"), event_type, data.get("recording_id")) != self._last_triggered
        ):
            self._last_triggered = (data.get("call_id"), event_type, data.get("recording_id"))
            attrs = {
                key: data.get(key) for key in ("call_id", "test", "drill", "source_id", "agency")
            }
            attrs.update(agency_fields(data.get("agency")))
            attrs["toneset_id"] = self.item_id
            attrs["recording_proxy_url"] = self._recording_proxy_url(data.get("recording_id"))
            attrs["recording_url"] = attrs["recording_proxy_url"]
            attrs["recording_id"] = data.get("recording_id")
            attrs["format"] = data.get("format")
            self._trigger_event(
                "recording_ready" if event_type == "RecordingStored" else "pre_alert", attrs
            )
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self._event_data()
        recording = (
            self.coordinator.latest_state.get("recording_events", {})
            .get(self.item_id, {})
            .get("recording_id")
        )
        proxy_url = self._recording_proxy_url(recording)
        attrs: dict[str, Any] = {
            "call_id": data.get("call_id"),
            "toneset_id": data.get("toneset_id"),
            "recording_url": proxy_url,
            "recording_proxy_url": proxy_url,
            "test": data.get("test", False),
        }
        attrs["drill"] = data.get("drill", False)
        attrs.update(agency_fields(data.get("agency")))
        call_id = data.get("call_id")
        if call_id in (None, ""):
            return attrs
        transcript = self.coordinator.latest_state.get("transcripts", {}).get(str(call_id))
        if isinstance(transcript, dict):
            attrs.update(transcript_attributes(transcript))
        targets = self.coordinator.latest_state.get("archives", {}).get(str(call_id))
        if isinstance(targets, dict):
            attrs["archive"] = list(targets.values())
        return attrs

    def _recording_proxy_url(self, value: Any) -> str | None:
        """Return the HA-authenticated recording proxy path when possible."""
        if value in (None, "") or not is_ascii_digits(str(value)):
            return None
        return f"/api/tonewatch/media/{self.coordinator.entry.entry_id}/{value}"


class ToneWatchActivityEvent(ToneWatchEntity, EventEntity):
    """Expose discovery and CAD enrichment as distinct event entities."""

    def __init__(self, coordinator: ToneWatchCoordinator, event_name: str) -> None:
        super().__init__(coordinator, "activity", event_name)
        self.event_name = event_name
        self._attr_event_types = [event_name]
        self._attr_translation_key = event_name
        self._seen_event: tuple[Any, ...] | None = None

    def _accepts(self, data: dict[str, Any]) -> bool:
        """Return whether a message carries what this entity needs to fire."""
        return True

    def _marker(self, data: dict[str, Any]) -> tuple[Any, ...]:
        """Identify one upstream message so a repeated coordinator update fires once."""
        return (
            data.get("cluster_id") or data.get("call_id"),
            data.get("observed_at") or data.get("matched_at"),
        )

    def _attributes(self, data: dict[str, Any]) -> dict[str, Any]:
        """Return the event attributes for one upstream message."""
        attrs: dict[str, Any] = {
            key: data.get(key)
            for key in (
                "call_id",
                "source_id",
                "cluster_id",
                "count",
                "feed_id",
                "incident_id",
                "test",
                "drill",
            )
            if key in data
        }
        candidate = data.get("candidate")
        if isinstance(candidate, dict):
            attrs["frequencies"] = candidate.get("frequencies")
            attrs["durations"] = candidate.get("durations")
        return attrs

    def _handle_coordinator_update(self) -> None:
        event = self.coordinator.latest_state.get("last_event") or {}
        data = event.get("data")
        if event.get("type") == self.event_name and isinstance(data, dict) and self._accepts(data):
            marker = self._marker(data)
            if marker != self._seen_event:
                self._seen_event = marker
                self._trigger_event(self.event_name, self._attributes(data))
        super()._handle_coordinator_update()


class ToneWatchCallEnrichedEvent(ToneWatchActivityEvent):
    """Fire when ToneWatch matches a call to a CAD incident.

    The incident is reduced to an allowlist of fields. Its address and cross streets are
    included only when the user opts in, and the incident is never written to the
    recorder, so it does not outlive ToneWatch's own CAD retention in Home Assistant.
    """

    _unrecorded_attributes = frozenset({"incident"})

    def __init__(self, coordinator: ToneWatchCoordinator) -> None:
        super().__init__(coordinator, "call_enriched")

    def _attributes(self, data: dict[str, Any]) -> dict[str, Any]:
        attrs = super()._attributes(data)
        incident = incident_fields(
            data.get("incident"), include_address=self.coordinator.include_incident_address
        )
        if incident is not None:
            attrs["incident"] = incident
        return attrs


class ToneWatchTranscriptEvent(ToneWatchActivityEvent):
    """Fire when ToneWatch stores a transcript for a closed call."""

    # Transcripts can contain names and addresses; keep them out of recorder history.
    _unrecorded_attributes = frozenset({"transcript"})

    def __init__(self, coordinator: ToneWatchCoordinator) -> None:
        super().__init__(coordinator, "call_transcribed")

    def _accepts(self, data: dict[str, Any]) -> bool:
        return data.get("call_id") not in (None, "")

    def _marker(self, data: dict[str, Any]) -> tuple[Any, ...]:
        return (data.get("call_id"), data.get("created_at"))

    def _attributes(self, data: dict[str, Any]) -> dict[str, Any]:
        transcript = transcript_fields(data)
        attrs = {key: value for key, value in transcript.items() if key != "text"}
        attrs.update(transcript_attributes(transcript))
        return attrs


class ToneWatchArchiveEvent(ToneWatchActivityEvent):
    """Fire when ToneWatch verifies a call's upload to an archive target."""

    def __init__(self, coordinator: ToneWatchCoordinator) -> None:
        super().__init__(coordinator, "call_archived")

    def _accepts(self, data: dict[str, Any]) -> bool:
        return data.get("call_id") not in (None, "") and data.get("target_id") not in (None, "")

    def _marker(self, data: dict[str, Any]) -> tuple[Any, ...]:
        return (data.get("call_id"), data.get("target_id"), data.get("archived_at"))

    def _attributes(self, data: dict[str, Any]) -> dict[str, Any]:
        call_id = str(data.get("call_id"))
        targets = self.coordinator.latest_state.get("archives", {}).get(call_id, {})
        return {
            "call_id": call_id,
            **archive_fields(data),
            "archive": list(targets.values()) if isinstance(targets, dict) else [],
        }
