"""WebSocket client tests with a fully mocked aiohttp session."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from multidict import CIMultiDict, CIMultiDictProxy
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from custom_components.tonewatch import api
from custom_components.tonewatch.const import DOMAIN, MAX_TRACKED_CALLS


class FakeWebSocket:
    def __init__(
        self, messages: list[dict[str, object] | str], close_code: int | None = None
    ) -> None:
        self.messages = messages
        self.sent: list[dict[str, object]] = []
        # A close code means the server closed the socket cleanly after the messages.
        self.close_code = close_code

    async def send_json(self, value: dict[str, object]) -> None:
        self.sent.append(value)

    def __aiter__(self) -> FakeWebSocket:
        return self

    async def __anext__(self) -> aiohttp.WSMessage:
        if self.messages:
            value = self.messages.pop(0)
            text = value if isinstance(value, str) else str(value).replace("'", '"')
            return aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, text, None)
        if self.close_code is not None:
            raise StopAsyncIteration
        raise aiohttp.ClientConnectionError("disconnected")


class FakeSocketContext:
    def __init__(self, websocket: FakeWebSocket) -> None:
        self.websocket = websocket

    async def __aenter__(self) -> FakeWebSocket:
        return self.websocket

    async def __aexit__(self, *_args: object) -> None:
        return None


class FakeSession:
    def __init__(self) -> None:
        self.websockets: list[FakeWebSocket] = []
        self.calls: list[tuple[str, dict[str, object]]] = []

    def ws_connect(self, url: str, **kwargs: object) -> FakeSocketContext:
        self.calls.append((url, kwargs))
        websocket = FakeWebSocket(
            [{"type": "ping", "data": {}}, {"type": "ToneDetected", "data": {"id": 1}}]
        )
        self.websockets.append(websocket)
        return FakeSocketContext(websocket)


async def test_websocket_auth_event_update_and_reconnect(hass: Any, monkeypatch: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"},
    )
    session = FakeSession()
    sleeps: list[float] = []
    coordinator: api.ToneWatchCoordinator | None = None

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        assert coordinator is not None
        if len(sleeps) == 3:
            coordinator._stopped.set()

    monkeypatch.setattr(api, "async_get_clientsession", lambda _hass, **_kwargs: session)
    coordinator = api.ToneWatchCoordinator(hass, entry, sleep=fake_sleep, random_fn=lambda: 0)

    async def initial_fetch() -> None:
        return None

    coordinator._async_initial_fetch = initial_fetch
    await coordinator.async_start()
    assert coordinator._task is not None
    await coordinator._task
    assert session.calls[0] == (
        "ws://tonewatch.local:8099/api/ws",
        {"headers": {"Authorization": "Bearer secret"}},
    )
    assert session.websockets[0].sent[0] == {"type": "subscribe", "topics": ["events"]}
    assert session.websockets[0].sent[1] == {"type": "pong"}
    assert coordinator.data is not None
    assert coordinator.data["last_event"] == {"type": "ToneDetected", "data": {"id": 1}}
    assert sleeps == [0.5, 1.0, 2.0]
    await coordinator.async_stop()


async def test_clean_unload_cancels_pending_connection(hass: Any, monkeypatch: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"},
    )

    async def wait_forever(_delay: float) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(api, "async_get_clientsession", lambda _hass, **_kwargs: FakeSession())
    coordinator = api.ToneWatchCoordinator(hass, entry, sleep=wait_forever)

    async def initial_fetch() -> None:
        return None

    coordinator._async_initial_fetch = initial_fetch
    await coordinator.async_start()
    await coordinator.async_stop()
    assert coordinator._task is None


async def test_stored_recording_resolves_all_tone_sets(hass: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"}
    )
    coordinator = api.ToneWatchCoordinator(hass, entry)
    paths: list[str] = []

    async def detail(_method: str, path: str, **_kwargs: Any) -> Any:
        paths.append(path)
        return {
            "source_id": "north",
            "tone_sets": [
                {"toneset_id": "fire", "agency": {"name": "Fire"}},
                {"toneset_id": "ems", "agency": {"name": "EMS"}},
            ],
            "recordings": [{"id": 88, "format": "ogg"}],
        }

    coordinator._async_api_json = detail
    await coordinator._handle_message(
        {
            "type": "RecordingStored",
            "data": {"call_id": "call-1", "recording_id": 88, "format": "ogg"},
        }
    )
    assert paths == ["/api/calls/call-1"]
    assert set(coordinator.latest_state["recording_events"]) == {"fire", "ems"}
    assert coordinator.latest_state["recording_events"]["fire"]["recording_id"] == 88
    assert coordinator.latest_state["recording_events"]["ems"]["agency"] == {"name": "EMS"}


async def test_uncommitted_recording_does_not_publish_playable_event(hass: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"}
    )
    coordinator = api.ToneWatchCoordinator(hass, entry)
    await coordinator._handle_message(
        {
            "type": "RecordingReady",
            "data": {"call_id": "call-1", "path": "private/call.mp3"},
        }
    )
    assert coordinator.latest_state["recording_events"] == {}


async def test_periodic_health_refresh_updates_diagnostics_and_version(hass: Any) -> None:
    """Operational state must not freeze after the initial API fetch."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"}
    )
    intervals: list[float] = []
    coordinator: api.ToneWatchCoordinator

    async def sleep(delay: float) -> None:
        intervals.append(delay)
        if len(intervals) > 1:
            coordinator._stopped.set()

    coordinator = api.ToneWatchCoordinator(hass, entry, health_sleep=sleep)
    coordinator.latest_state["health"] = {"north": False}

    async def health(_method: str, _path: str, **_kwargs: Any) -> Any:
        return {
            "build": {"version": "0.6.3"},
            "sources": [
                {"id": "north", "feed_health_history": [{"healthy": True}]},
                {"id": "south", "feed_health_history": []},
            ],
            "cad_feeds": [{"id": 2, "connected": True}],
            "outputs": [],
            "storage": {"days_remaining": 12},
        }

    coordinator._async_api_json = health
    await coordinator._poll_health()
    assert intervals == [60, 60]
    assert coordinator.latest_state["health"] == {"north": True}
    assert coordinator.latest_state["storage"] == {"days_remaining": 12}
    assert coordinator.latest_state["cad_feeds"][0]["connected"] is True
    assert coordinator.app_version == "0.6.3"


async def test_stored_recording_rejects_missing_detail(hass: Any) -> None:
    """An unavailable detail row must never produce a broken playback event."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"}
    )
    coordinator = api.ToneWatchCoordinator(hass, entry)

    async def missing(_method: str, _path: str, **_kwargs: Any) -> Any:
        return {"recordings": [], "tone_sets": [{"toneset_id": "fire"}]}

    coordinator._async_api_json = missing
    await coordinator._handle_message(
        {"type": "RecordingStored", "data": {"call_id": "call-1", "recording_id": 7}}
    )
    assert coordinator.latest_state["recording_events"] == {}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (aiohttp.ClientConnectionError("offline"), ConfigEntryNotReady),
        (
            aiohttp.ClientResponseError(None, (), status=401),
            ConfigEntryAuthFailed,
        ),
    ],
)
async def test_initial_fetch_failure_has_no_orphan_tasks(
    hass: Any, error: Exception, expected: type[Exception]
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"}
    )
    coordinator = api.ToneWatchCoordinator(hass, entry)

    async def fail() -> None:
        raise error

    coordinator._async_initial_fetch = fail
    with pytest.raises(expected):
        await coordinator.async_start()
    assert coordinator._task is None
    assert coordinator._health_task is None


async def test_disconnect_and_reconnect_are_logged_once(hass: Any, caplog: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"},
    )
    coordinator = api.ToneWatchCoordinator(hass, entry)
    caplog.set_level(logging.INFO, logger="custom_components.tonewatch.api")
    coordinator._mark_connected()
    coordinator._mark_disconnected(RuntimeError("offline"))
    coordinator._mark_disconnected(RuntimeError("still offline"))
    coordinator._mark_connected()
    coordinator._mark_connected()
    assert caplog.messages.count("ToneWatch WebSocket connected") == 2
    assert (
        sum(message.startswith("ToneWatch WebSocket disconnected") for message in caplog.messages)
        == 1
    )


def _entry(hass: Any | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={"host": "tonewatch.local", "port": 8099, "api_token": "secret"},
    )
    if hass is not None:
        entry.add_to_hass(hass)
    return entry


def _handshake_error(status: int) -> aiohttp.WSServerHandshakeError:
    url = URL("ws://tonewatch.local:8099/api/ws")
    info = aiohttp.RequestInfo(url, "GET", CIMultiDictProxy(CIMultiDict()), url)
    return aiohttp.WSServerHandshakeError(info, (), status=status)


class ScriptedSession:
    """Session whose connections follow a script of websockets or handshake errors."""

    def __init__(self, script: list[FakeWebSocket | Exception]) -> None:
        self.script = script
        self.calls = 0

    def ws_connect(self, _url: str, **_kwargs: object) -> FakeSocketContext:
        self.calls += 1
        step = self.script.pop(0) if self.script else FakeWebSocket([])
        if isinstance(step, Exception):
            raise step
        return FakeSocketContext(step)


async def _run(
    hass: Any,
    monkeypatch: Any,
    entry: MockConfigEntry,
    session: ScriptedSession,
    *,
    monotonic: Any = None,
) -> tuple[api.ToneWatchCoordinator, list[float]]:
    sleeps: list[float] = []
    coordinator: api.ToneWatchCoordinator | None = None

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        assert coordinator is not None
        if len(sleeps) >= 3:
            coordinator._stopped.set()

    async def no_refresh() -> None:
        return None

    monkeypatch.setattr(api, "async_get_clientsession", lambda _hass, **_kwargs: session)
    extra = {"monotonic": monotonic} if monotonic is not None else {}
    coordinator = api.ToneWatchCoordinator(
        hass, entry, sleep=fake_sleep, random_fn=lambda: 1, **extra
    )
    coordinator._async_refresh_config = no_refresh
    await coordinator._run()
    await hass.async_block_till_done()
    return coordinator, sleeps


async def test_malformed_ws_frame_does_not_kill_push_task(
    hass: Any, monkeypatch: Any, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.tonewatch.api")
    body = "fixture-frame {not json at 12 Example Lane"
    session = ScriptedSession([FakeWebSocket([body, {"type": "ToneDetected", "data": {"id": 2}}])])
    coordinator, sleeps = await _run(hass, monkeypatch, _entry(), session)
    # The bad frame was skipped, the next frame was handled, and the loop reconnected.
    assert coordinator.latest_state["last_event"] == {"type": "ToneDetected", "data": {"id": 2}}
    assert sleeps == [1.0, 2.0, 4.0]
    assert "Skipped a ToneWatch WebSocket frame that is not valid JSON" in caplog.messages
    assert "Example Lane" not in caplog.text


@pytest.mark.parametrize(
    "rejection",
    [
        _handshake_error(401),
        _handshake_error(403),
        FakeWebSocket([], close_code=4401),
        FakeWebSocket([], close_code=4403),
    ],
    ids=["http-401", "http-403", "close-4401", "close-4403"],
)
async def test_ws_auth_rejection_starts_reauth_and_stops_retrying(
    hass: Any, monkeypatch: Any, rejection: FakeWebSocket | Exception
) -> None:
    entry = _entry(hass)
    session = ScriptedSession([rejection])
    coordinator, sleeps = await _run(hass, monkeypatch, entry, session)
    assert session.calls == 1
    assert sleeps == []
    assert coordinator.connection_state == "disconnected"
    assert isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    flows = list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"


async def test_other_handshake_failures_keep_retrying(hass: Any, monkeypatch: Any) -> None:
    entry = _entry(hass)
    error = _handshake_error(502)
    session = ScriptedSession([error, error, error])
    _, sleeps = await _run(hass, monkeypatch, entry, session)
    assert session.calls == 3
    assert sleeps == [1.0, 2.0, 4.0]
    assert not list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def test_backoff_resets_after_a_healthy_session(hass: Any, monkeypatch: Any) -> None:
    now = [0.0]

    def monotonic() -> float:
        # Each session seems to last two minutes.
        now[0] += 120
        return now[0]

    session = ScriptedSession([FakeWebSocket([]) for _ in range(3)])
    _, sleeps = await _run(hass, monkeypatch, _entry(), session, monotonic=monotonic)
    assert sleeps == [1.0, 1.0, 1.0]


async def test_backoff_grows_while_sessions_drop_at_once(hass: Any, monkeypatch: Any) -> None:
    session = ScriptedSession([FakeWebSocket([]) for _ in range(3)])
    _, sleeps = await _run(hass, monkeypatch, _entry(), session, monotonic=lambda: 5.0)
    assert sleeps == [1.0, 2.0, 4.0]


async def test_active_calls_are_capped(hass: Any) -> None:
    coordinator = api.ToneWatchCoordinator(hass, _entry())
    agency = {"id": "fire", "name": "Fire", "lat": 40.0, "lon": -105.0}
    for number in range(MAX_TRACKED_CALLS + 5):
        coordinator._apply_event(
            {"type": "ToneDetected", "data": {"call_id": f"call-{number}", "agency": agency}}
        )
    active = coordinator.latest_state["active_calls"]
    assert len(active) == MAX_TRACKED_CALLS
    assert "call-0" not in active
    assert f"call-{MAX_TRACKED_CALLS + 4}" in active
