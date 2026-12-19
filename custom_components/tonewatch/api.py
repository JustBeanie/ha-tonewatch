"""ToneWatch WebSocket client and push data coordinator."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .agency import agency_fields, agency_location
from .call_data import archive_fields, incident_fields, transcript_fields
from .const import (
    BASE_BACKOFF,
    CONF_INCLUDE_INCIDENT_ADDRESS,
    CONF_SSL,
    CONF_VERIFY_SSL,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    EVENT_CALL_ARCHIVED,
    EVENT_CALL_TRANSCRIBED,
    EVENT_TOPICS,
    HEALTHY_SESSION_SECONDS,
    MAX_BACKOFF,
    MAX_TRACKED_CALLS,
    WS_AUTH_CLOSE_CODES,
    WS_PATH,
)
from .repairs import async_update_repairs
from .urls import api_origin, recording_url

_LOGGER = logging.getLogger(__name__)

type Sleep = Callable[[float], Awaitable[None]]
type Random = Callable[[], float]
type Clock = Callable[[], float]
type EventData = dict[str, Any]
AUTH_REJECTED_STATUSES = frozenset({401, 403})


def _websocket_url(base_url: str) -> str:
    """Convert an HTTP origin into the ToneWatch WebSocket endpoint."""
    parsed = urlsplit(base_url)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return urlunsplit((scheme, parsed.netloc, WS_PATH, "", ""))


class ToneWatchCoordinator(DataUpdateCoordinator[EventData]):
    """Maintain the latest event state from ToneWatch's push stream."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry[dict[str, object]],
        *,
        sleep: Sleep = asyncio.sleep,
        health_sleep: Sleep = asyncio.sleep,
        random_fn: Random = random.random,
        monotonic: Clock = time.monotonic,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_method=self._async_no_poll,
            config_entry=entry,
        )
        self.entry = entry
        self._sleep = sleep
        self._health_sleep = health_sleep
        self._random = random_fn
        self._monotonic = monotonic
        self._task: asyncio.Task[None] | None = None
        self._health_task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()
        self.latest_state: EventData = {
            "events": [],
            "last_event": None,
            "by_type": {},
            "recording_events": {},
            "active_calls": {},
            "transcripts": {},
            "archives": {},
        }
        self._connected = False
        self._disconnected_at: float | None = None

    @property
    def connection_state(self) -> str:
        """Return the current push connection state."""
        if self._connected:
            return "connected"
        if self._disconnected_at is not None or not self.last_update_success:
            return "disconnected"
        return "connecting"

    @property
    def disconnected_for(self) -> float:
        """Return the elapsed time since the WebSocket disconnected."""
        if self._disconnected_at is None:
            return 0.0
        return max(0.0, time.monotonic() - self._disconnected_at)

    @property
    def app_version(self) -> str | None:
        """Return the app version from the latest health response."""
        value = self.latest_state.get("app_version")
        return value if isinstance(value, str) else None

    async def _async_api_json(
        self, method: str, path: str, *, json: dict[str, Any] | None = None
    ) -> Any:
        """Make an authenticated API request without exposing credentials."""
        async with self.session.request(
            method,
            f"{self.base_url}{path}",
            headers={"Authorization": self.authorization},
            json=json,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            response.raise_for_status()
            return await response.json()

    async def async_request(
        self, method: str, path: str, *, json: dict[str, Any] | None = None
    ) -> Any:
        """Expose authenticated REST writes to entities."""
        return await self._async_api_json(method, path, json=json)

    async def _async_initial_fetch(self) -> None:
        """Hydrate configuration and health once before the push stream starts."""
        tonesets = await self._async_api_json("GET", "/api/tonesets")
        configured_sources = await self._async_api_json("GET", "/api/sources")
        health = await self._async_api_json("GET", "/api/admin/health")
        sources = health if isinstance(health, list) else health.get("sources", [])
        health_by_source = {
            str(item["id"]): bool(item["feed_health_history"][-1]["healthy"])
            if item.get("feed_health_history")
            else None
            for item in sources
            if isinstance(item, dict) and item.get("id") is not None
        }
        self.latest_state.update(
            {
                "tonesets": tonesets if isinstance(tonesets, list) else [],
                "sources": sources if isinstance(sources, list) else [],
                "configured_sources": configured_sources
                if isinstance(configured_sources, list)
                else [],
                "cad_feeds": health.get("cad_feeds", []) if isinstance(health, dict) else [],
                "outputs": health.get("outputs", []) if isinstance(health, dict) else [],
                "storage": health.get("storage", {}) if isinstance(health, dict) else {},
                "health": {
                    source_id: value
                    for source_id, value in health_by_source.items()
                    if value is not None
                },
            }
        )
        if isinstance(health, dict):
            build = health.get("build")
            version = build.get("version") if isinstance(build, dict) else health.get("version")
            if isinstance(version, str):
                self.latest_state["app_version"] = version
        async_update_repairs(self.hass, self.app_version, self.disconnected_for)
        self.async_set_updated_data(self.latest_state)

    async def _poll_health(self) -> None:
        """Refresh low-frequency operational data without subscribing to audio telemetry."""
        while not self._stopped.is_set():
            await self._health_sleep(60)
            if self._stopped.is_set():
                return
            try:
                health = await self._async_api_json("GET", "/api/admin/health")
            except (aiohttp.ClientError, OSError, RuntimeError, TimeoutError):
                continue
            if not isinstance(health, dict):
                continue
            for key in ("sources", "cad_feeds", "outputs", "storage"):
                if key in health:
                    self.latest_state[key] = health[key]
            for source in health.get("sources", []):
                if not isinstance(source, dict) or source.get("id") is None:
                    continue
                history = source.get("feed_health_history")
                if isinstance(history, list) and history and isinstance(history[-1], dict):
                    self.latest_state.setdefault("health", {})[str(source["id"])] = bool(
                        history[-1].get("healthy")
                    )
            build = health.get("build")
            version = build.get("version") if isinstance(build, dict) else health.get("version")
            if isinstance(version, str):
                self.latest_state["app_version"] = version
            async_update_repairs(self.hass, self.app_version, self.disconnected_for)
            self.async_set_updated_data(self.latest_state)

    async def _async_no_poll(self) -> EventData:
        """Provide the coordinator's initial push-backed value."""
        return self.latest_state

    @property
    def ssl(self) -> bool:
        """Return whether the connection to ToneWatch uses HTTPS and WSS."""
        return bool(self.entry.data.get(CONF_SSL, DEFAULT_SSL))

    @property
    def verify_ssl(self) -> bool:
        """Return whether the ToneWatch certificate is verified."""
        return bool(self.entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL))

    @property
    def include_incident_address(self) -> bool:
        """Return whether CAD incident addresses are published to Home Assistant."""
        return bool(self.entry.options.get(CONF_INCLUDE_INCIDENT_ADDRESS, False))

    @property
    def session(self) -> aiohttp.ClientSession:
        """Return Home Assistant's shared session with the configured certificate checks."""
        return async_get_clientsession(self.hass, verify_ssl=self.verify_ssl)

    @property
    def base_url(self) -> str:
        """Return the configured API origin."""
        return api_origin(str(self.entry.data["host"]), int(self.entry.data["port"]), ssl=self.ssl)

    @property
    def websocket_url(self) -> str:
        """Return the configured WebSocket URL."""
        return _websocket_url(self.base_url)

    @property
    def authorization(self) -> str:
        """Return the bearer authorization value without logging it."""
        return f"Bearer {self.entry.data['api_token']}"

    async def async_start(self) -> None:
        """Start the reconnecting WebSocket task."""
        if self._task is None or self._task.done():
            self._stopped.clear()
            try:
                await self._async_initial_fetch()
            except aiohttp.ClientResponseError as err:
                if err.status in (401, 403):
                    raise ConfigEntryAuthFailed("ToneWatch API token was rejected") from err
                raise ConfigEntryNotReady("ToneWatch initial API fetch failed") from err
            except (
                aiohttp.ClientError,
                OSError,
                RuntimeError,
                TimeoutError,
                AttributeError,
            ) as err:
                raise ConfigEntryNotReady("ToneWatch initial API fetch failed") from err
            self._task = asyncio.create_task(self._run(), name=f"tonewatch-{self.entry.entry_id}")
            self._health_task = asyncio.create_task(
                self._poll_health(), name=f"tonewatch-health-{self.entry.entry_id}"
            )

    async def async_stop(self) -> None:
        """Stop the WebSocket task and release its resources."""
        self._stopped.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._health_task is not None:
            self._health_task.cancel()
            await asyncio.gather(self._health_task, return_exceptions=True)
            self._health_task = None

    async def _run(self) -> None:
        """Connect, consume events, and retry with bounded jittered backoff."""
        attempt = 0
        session = self.session
        while not self._stopped.is_set():
            connected_at: float | None = None
            try:
                async with session.ws_connect(
                    self.websocket_url,
                    headers={"Authorization": self.authorization},
                ) as websocket:
                    connected_at = self._monotonic()
                    self._mark_connected()
                    async_update_repairs(self.hass, self.app_version, self.disconnected_for)
                    await websocket.send_json({"type": "subscribe", "topics": EVENT_TOPICS})
                    await self._async_refresh_config()
                    self.async_set_updated_data(self.latest_state)
                    await self._consume(websocket)
                if websocket.close_code in WS_AUTH_CLOSE_CODES:
                    self._auth_rejected(f"WebSocket closed with code {websocket.close_code}")
                    return
                if not self._stopped.is_set():
                    self._mark_disconnected()
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, OSError, RuntimeError, TimeoutError) as err:
                if self._stopped.is_set():
                    return
                if (
                    isinstance(err, aiohttp.ClientResponseError)
                    and err.status in AUTH_REJECTED_STATUSES
                ):
                    self._auth_rejected(f"HTTP {err.status}")
                    return
                self.async_set_update_error(err)
                self._mark_disconnected(err)
                async_update_repairs(self.hass, self.app_version, self.disconnected_for)
            if self._stopped.is_set():
                return
            if (
                connected_at is not None
                and self._monotonic() - connected_at >= HEALTHY_SESSION_SECONDS
            ):
                # A healthy session ends the outage; the next one starts from the base delay.
                attempt = 0
            delay = min(MAX_BACKOFF, BASE_BACKOFF * (2**attempt))
            delay *= 0.5 + self._random() * 0.5
            attempt = min(attempt + 1, 30)
            async_update_repairs(self.hass, self.app_version, self.disconnected_for)
            await self._sleep(delay)

    def _auth_rejected(self, reason: str) -> None:
        """Stop reconnecting with a rejected token and ask the user to reauthenticate.

        Retrying cannot succeed until the token changes. A successful reauthentication
        reloads the entry, which starts a new connection with the new token.
        """
        error = ConfigEntryAuthFailed(f"ToneWatch rejected the API token ({reason})")
        self.async_set_update_error(error)
        self._mark_disconnected(error)
        async_update_repairs(self.hass, self.app_version, self.disconnected_for)
        self.entry.async_start_reauth(self.hass)

    def _mark_disconnected(self, error: Exception | None = None) -> None:
        """Record a disconnected transition and log it once."""
        was_disconnected = not self._connected and self._disconnected_at is not None
        self._connected = False
        self._disconnected_at = self._disconnected_at or time.monotonic()
        if self.latest_state.get("active_calls"):
            # CallClosed events can be missed while disconnected, so stop showing calls
            # that can no longer be tracked.
            self.latest_state["active_calls"] = {}
            self.async_update_listeners()
        if not was_disconnected:
            if error is None:
                _LOGGER.warning("ToneWatch WebSocket disconnected")
            else:
                _LOGGER.warning("ToneWatch WebSocket disconnected: %s", error)

    def _mark_connected(self) -> None:
        """Record a connected transition and log it once."""
        was_connected = self._connected
        self._connected = True
        self._disconnected_at = None
        if not was_connected:
            _LOGGER.info("ToneWatch WebSocket connected")

    async def _consume(self, websocket: aiohttp.ClientWebSocketResponse) -> None:
        """Consume server messages until the socket closes."""
        async for message in websocket:
            if message.type is aiohttp.WSMsgType.TEXT:
                try:
                    payload = message.json()
                except ValueError:
                    # The frame body is not logged; it can carry call details.
                    _LOGGER.debug("Skipped a ToneWatch WebSocket frame that is not valid JSON")
                    continue
                if isinstance(payload, dict):
                    if payload.get("type") == "ping":
                        await websocket.send_json({"type": "pong"})
                        continue
                    await self._handle_message(payload)
            elif message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                return

    async def _handle_message(self, payload: dict[str, Any]) -> None:
        """Update state for a protocol message and answer server heartbeats."""
        message_type = payload.get("type")
        if message_type == "ping":
            return
        if message_type in {"subscribed", "pong"}:
            return
        event = {"type": message_type, "data": payload.get("data", {})}
        if message_type == "RecordingStored":
            await self._resolve_recording_event(event)
        events = self.latest_state.setdefault("events", [])
        if isinstance(events, list):
            events.append(event)
            del events[:-100]
        by_type = self.latest_state.setdefault("by_type", {})
        if isinstance(by_type, dict) and isinstance(message_type, str):
            by_type[message_type] = event["data"]
        self.latest_state["last_event"] = event
        self._apply_event(event)
        self.async_set_updated_data(self.latest_state)

    async def _resolve_recording_event(self, event: EventData) -> None:
        """Resolve a committed recording to its tone sets and playable API ID."""
        data = event.get("data")
        if (
            not isinstance(data, dict)
            or not data.get("call_id")
            or not isinstance(data.get("recording_id"), int)
        ):
            return
        try:
            detail = await self._async_api_json(
                "GET", f"/api/calls/{quote(str(data['call_id']), safe='')}"
            )
        except (aiohttp.ClientError, OSError, RuntimeError, TimeoutError) as err:
            _LOGGER.warning("ToneWatch recording detail unavailable: %s", err)
            return
        if not isinstance(detail, dict):
            return
        recordings = detail.get("recordings")
        if not isinstance(recordings, list):
            return
        recording = next(
            (
                item
                for item in recordings
                if isinstance(item, dict) and item.get("id") == data["recording_id"]
            ),
            None,
        )
        if recording is None:
            return
        events = self.latest_state.setdefault("recording_events", {})
        if not isinstance(events, dict):
            return
        tone_sets = detail.get("tone_sets")
        for tone in tone_sets if isinstance(tone_sets, list) else []:
            if not isinstance(tone, dict) or not tone.get("toneset_id"):
                continue
            events[str(tone["toneset_id"])] = {
                **data,
                "agency": tone.get("agency"),
                "recording_id": recording["id"],
                "format": recording.get("format", data.get("format", "mp3")),
                "source_id": detail.get("source_id", data.get("source_id")),
            }

    def _apply_event(self, event: EventData) -> None:
        """Apply a protocol event to the small state projection used by entities."""
        data = event.get("data")
        if not isinstance(data, dict):
            return
        event_type = event.get("type")
        if event_type == "ToneDetected":
            self.latest_state["call_active"] = True
            self.latest_state["last_call"] = data
            bus_data = {
                key: data.get(key)
                for key in ("call_id", "toneset_id", "source_id", "test", "drill")
            }
            bus_data.update(agency_fields(data.get("agency")))
            bus_data["recording_url"] = recording_url(
                self.base_url, data.get("recording_id") or data.get("path")
            )
            self.hass.bus.async_fire("tonewatch_detected", bus_data)
            self._track_active_call(data)
        elif event_type == "RecordingReady":
            self.latest_state["last_call"] = {**self.latest_state.get("last_call", {}), **data}
        elif event_type == "CallClosed":
            self.latest_state["call_active"] = False
            active_calls = self.latest_state.get("active_calls")
            if isinstance(active_calls, dict):
                active_calls.pop(str(data.get("call_id")), None)
        elif event_type == "FeedHealthChanged":
            health = self.latest_state.setdefault("health", {})
            if isinstance(health, dict) and data.get("source_id") is not None:
                health[str(data["source_id"])] = bool(data.get("healthy"))
        elif event_type == "SquelchChanged":
            for source in self.latest_state.get("sources", []):
                if isinstance(source, dict) and str(source.get("id")) == str(data.get("source_id")):
                    source["squelch_open"] = data.get("open")
        elif event_type == "call_enriched":
            last_call = self.latest_state.get("last_call", {})
            if isinstance(last_call, dict) and last_call.get("call_id") == data.get("call_id"):
                last_call["cad_incident"] = incident_fields(
                    data.get("incident"), include_address=self.include_incident_address
                )
        elif event_type == "call_transcribed":
            self._apply_transcript(data)
        elif event_type == "call_archived":
            self._apply_archive(data)
        elif event_type == "ConfigChanged":
            self.hass.async_create_task(self._async_refresh_config())

    def _recent_calls(self, key: str) -> dict[str, Any] | None:
        """Return a per-call store from the state projection, or None if it is malformed."""
        store = self.latest_state.setdefault(key, {})
        return store if isinstance(store, dict) else None

    @staticmethod
    def _remember(store: dict[str, Any], call_id: str, value: Any) -> None:
        """Store a value for a call, keeping only the most recently updated calls."""
        store.pop(call_id, None)
        store[call_id] = value
        while len(store) > MAX_TRACKED_CALLS:
            del store[next(iter(store))]

    def _apply_transcript(self, data: dict[str, Any]) -> None:
        """Keep a call's transcript and publish it in full on the event bus.

        Transcripts can contain personal information, so their text is never logged.
        """
        transcript = transcript_fields(data)
        call_id = transcript.get("call_id")
        store = self._recent_calls("transcripts")
        if call_id in (None, "") or store is None:
            return
        transcript["call_id"] = str(call_id)
        self._remember(store, str(call_id), transcript)
        self.hass.bus.async_fire(EVENT_CALL_TRANSCRIBED, dict(transcript))

    def _apply_archive(self, data: dict[str, Any]) -> None:
        """Accumulate per-target archive status for a call and publish each upload."""
        call_id = data.get("call_id")
        status = archive_fields(data)
        target_id = status.get("target_id")
        store = self._recent_calls("archives")
        if call_id in (None, "") or target_id in (None, "") or store is None:
            return
        targets = store.get(str(call_id))
        targets = dict(targets) if isinstance(targets, dict) else {}
        # A target that archives the same call again replaces its earlier status.
        targets[str(target_id)] = status
        self._remember(store, str(call_id), targets)
        self.hass.bus.async_fire(
            EVENT_CALL_ARCHIVED,
            {"call_id": str(call_id), **status, "archive": list(targets.values())},
        )

    def _track_active_call(self, data: dict[str, Any]) -> None:
        """Remember an open call whose agency has coordinates, for geo_location entities."""
        call_id = data.get("call_id")
        location = agency_location(data.get("agency"))
        if call_id in (None, "") or location is None:
            return
        active_calls = self.latest_state.setdefault("active_calls", {})
        if not isinstance(active_calls, dict):
            return
        # A call can match several tone sets; the first agency with a location wins,
        # matching how ToneWatch picks the location for its own alerts.
        active_calls.setdefault(
            str(call_id),
            {
                "call_id": str(call_id),
                "source_id": data.get("source_id"),
                "test": bool(data.get("test")),
                "drill": bool(data.get("drill")),
                **location,
            },
        )
        # Closes can be missed, so keep only the most recently opened calls on the map.
        while len(active_calls) > MAX_TRACKED_CALLS:
            del active_calls[next(iter(active_calls))]

    async def _async_refresh_config(self) -> None:
        """Refresh configured entities after a pushed configuration change."""
        try:
            tonesets = await self._async_api_json("GET", "/api/tonesets")
            sources = await self._async_api_json("GET", "/api/sources")
            health = await self._async_api_json("GET", "/api/admin/health")
        except (aiohttp.ClientError, OSError, RuntimeError, TimeoutError, AttributeError):
            return
        self.latest_state["tonesets"] = tonesets if isinstance(tonesets, list) else []
        self.latest_state["configured_sources"] = sources if isinstance(sources, list) else []
        if isinstance(health, dict):
            for key in ("sources", "cad_feeds", "outputs", "storage"):
                if key in health:
                    self.latest_state[key] = health[key]
        self.async_set_updated_data(self.latest_state)
