"""Live feed browsing, resolution, and the live stream proxy."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from homeassistant.components.media_source import Unresolvable
from homeassistant.components.media_source.models import MediaSourceItem
from homeassistant.helpers.http import KEY_AUTHENTICATED
from homeassistant.setup import async_setup_component
from multidict import CIMultiDict, CIMultiDictProxy
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from custom_components.tonewatch import api, media_source
from custom_components.tonewatch.const import DOMAIN

# Home Assistant's own http component still uses plain str application keys, which
# aiohttp 3.13+ reports with NotAppKeyWarning; the suite turns warnings into errors.
pytestmark = pytest.mark.filterwarnings("ignore::aiohttp.web_exceptions.NotAppKeyWarning")

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

TOKEN = "fixture-" + "api-token"
BASE = "http://tonewatch.local:8099"
LIVE_CONFIG = {
    "live_stream": {"enabled": True},
    "sources": [
        {"id": "north", "name": "North", "live_stream_enabled": True},
        {"id": "south", "name": "South", "live_stream_enabled": False},
        {"id": "east", "name": "East"},
    ],
}


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="live-entry",
        data={
            "host": "tonewatch.local",
            "port": 8099,
            "api_token": TOKEN,
            "instance_id": "live-instance",
        },
    )


@pytest.fixture
def entry() -> MockConfigEntry:
    return _entry()


class HeadResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    async def __aenter__(self) -> HeadResponse:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


class Upstream:
    """A ToneWatch live stream that keeps sending until it is closed."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.closed = asyncio.Event()
        self.headers: dict[str, str] = {}
        self.content = self

    async def iter_any(self) -> AsyncIterator[bytes]:
        while not self.closed.is_set():
            yield b"\xff\xfb" + b"\x00" * 62
            await asyncio.sleep(0.01)

    def close(self) -> None:
        self.closed.set()

    async def __aenter__(self) -> Upstream:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


class Session:
    """Stand-in for Home Assistant's shared aiohttp session, as seen by the proxy."""

    def __init__(self, head_status: int = 200, upstream_status: int = 200) -> None:
        self.head_status = head_status
        self.upstream_status = upstream_status
        self.head_calls: list[tuple[str, dict[str, Any]]] = []
        self.get_calls: list[tuple[str, dict[str, Any]]] = []
        self.upstreams: list[Upstream] = []
        self.head_error: Exception | None = None
        self.get_error: Exception | None = None
        self.fixed: Upstream | None = None

    def head(self, url: str, **kwargs: Any) -> HeadResponse:
        self.head_calls.append((url, kwargs))
        if self.head_error is not None:
            raise self.head_error
        return HeadResponse(self.head_status)

    def get(self, url: str, **kwargs: Any) -> Upstream:
        self.get_calls.append((url, kwargs))
        if self.get_error is not None:
            raise self.get_error
        upstream = self.fixed or Upstream(self.upstream_status)
        self.upstreams.append(upstream)
        return upstream


class Minter:
    """Fake ToneWatch REST API that issues a new signed URL per request."""

    def __init__(self) -> None:
        self.issued: list[str] = []
        self.error: Exception | None = None
        self.url_override: str | None = None

    async def __call__(self, method: str, path: str, **_kwargs: Any) -> Any:
        if method == "GET" and path == "/api/config":
            return LIVE_CONFIG
        assert (method, path) == ("POST", "/api/sources/north/live-url")
        if self.error is not None:
            raise self.error
        token = f"v1.1900000000.nonce{len(self.issued)}.SIGNATURE{len(self.issued)}"
        self.issued.append(token)
        url = self.url_override or f"/api/sources/north/live.mp3?t={token}"
        return {"url": url, "expires_at": "2030-03-17T17:46:40Z"}


def _coordinator(hass: Any, entry: MockConfigEntry, minter: Minter) -> Any:
    coordinator = api.ToneWatchCoordinator(hass, entry)
    coordinator._async_api_json = minter
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    return coordinator


async def test_a_live_folder_lists_enabled_sources_and_resolves_to_proxy(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    minter = Minter()
    _coordinator(hass, entry, minter)
    session = Session()
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: session)
    source = media_source.ToneWatchMediaSource(hass)

    instance = await source.async_browse_media(
        MediaSourceItem(hass, DOMAIN, "instance/live-entry", None)
    )
    assert "Live feeds" in [child.title for child in instance.children or []]
    live = await source.async_browse_media(
        MediaSourceItem(hass, DOMAIN, "instance/live-entry/live", None)
    )
    assert [(child.identifier, child.title) for child in live.children or []] == [
        ("live/live-entry/north", "North"),
        ("live/live-entry/east", "East"),
    ]
    assert all(child.can_play for child in live.children or [])

    resolved = await source.async_resolve_media(
        MediaSourceItem(hass, DOMAIN, "live/live-entry/north", None)
    )
    assert resolved.url == "/api/tonewatch/live/live-entry/north"
    assert resolved.mime_type == "audio/mpeg"
    assert session.head_calls[0][0] == f"{BASE}/api/sources/north/live.mp3"
    assert session.head_calls[0][1]["headers"] == {"Authorization": f"Bearer {TOKEN}"}
    # Resolving never mints a signed URL or opens a stream.
    assert minter.issued == []
    assert session.get_calls == []

    session.head_status = 404
    for identifier in ("live/live-entry/south", "live/live-entry/unknown"):
        with pytest.raises(Unresolvable):
            await source.async_resolve_media(MediaSourceItem(hass, DOMAIN, identifier, None))
    session.head_status = 500
    with pytest.raises(Unresolvable):
        await source.async_resolve_media(
            MediaSourceItem(hass, DOMAIN, "live/live-entry/north", None)
        )
    session.head_error = aiohttp.ClientConnectionError(f"{BASE} refused")
    with pytest.raises(Unresolvable):
        await source.async_resolve_media(
            MediaSourceItem(hass, DOMAIN, "live/live-entry/north", None)
        )
    with pytest.raises(Unresolvable):
        await source.async_resolve_media(
            MediaSourceItem(hass, DOMAIN, "live/other-entry/north", None)
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"live_stream": {"enabled": False}, "sources": LIVE_CONFIG["sources"]},
        {"sources": LIVE_CONFIG["sources"]},
        [],
    ],
)
async def test_a_live_folder_is_empty_when_live_streaming_is_off(
    hass: Any, entry: MockConfigEntry, payload: Any
) -> None:
    coordinator = api.ToneWatchCoordinator(hass, entry)

    async def config(_method: str, _path: str, **_kwargs: Any) -> Any:
        return payload

    coordinator._async_api_json = config
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    live = await media_source.ToneWatchMediaSource(hass).async_browse_media(
        MediaSourceItem(hass, DOMAIN, "instance/live-entry/live", None)
    )
    assert live.children == []


async def test_a_live_folder_reports_unreachable_app(hass: Any, entry: MockConfigEntry) -> None:
    coordinator = api.ToneWatchCoordinator(hass, entry)

    async def fail(_method: str, _path: str, **_kwargs: Any) -> Any:
        raise aiohttp.ClientConnectionError

    coordinator._async_api_json = fail
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    with pytest.raises(Unresolvable):
        await media_source.ToneWatchMediaSource(hass).async_browse_media(
            MediaSourceItem(hass, DOMAIN, "instance/live-entry/live", None)
        )


async def _http(hass: Any, monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    assert await async_setup_component(hass, "http", {})
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: session)
    await media_source.async_get_media_source(hass)


async def test_b_proxy_mints_per_playback_and_releases_upstream_on_disconnect(
    hass: Any,
    hass_client: Any,
    entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.tonewatch")
    minter = Minter()
    _coordinator(hass, entry, minter)
    session = Session()
    await _http(hass, monkeypatch, session)
    client = await hass_client()

    for playback in range(2):
        response = await client.get("/api/tonewatch/live/live-entry/north")
        assert response.status == 200
        assert response.headers["Content-Type"] == "audio/mpeg"
        assert response.headers["Cache-Control"] == "no-store"
        body = await response.content.readany()
        assert body.startswith(b"\xff\xfb")
        upstream = session.upstreams[playback]
        assert not upstream.closed.is_set()
        # The player goes away mid-stream.
        response.close()
        await asyncio.wait_for(upstream.closed.wait(), timeout=5)
        token = minter.issued[playback]
        assert token not in body.decode("latin-1")
        assert token not in str(dict(response.headers))

    # A fresh signed URL is minted for every playback and used only server-side.
    assert len(set(minter.issued)) == 2
    assert [url for url, _kwargs in session.get_calls] == [
        f"{BASE}/api/sources/north/live.mp3?t={token}" for token in minter.issued
    ]
    # The signed URL authenticates on its own; the API token is not sent with it.
    assert all("headers" not in kwargs for _url, kwargs in session.get_calls)
    for token in minter.issued:
        assert token not in caplog.text
    assert TOKEN not in caplog.text


@pytest.mark.parametrize(
    "case",
    [
        ("mint_404", 404),
        ("mint_503", 503),
        ("mint_500", 502),
        ("mint_garbage", 502),
        ("mint_other_host", 502),
        ("upstream_404", 404),
        ("upstream_503", 503),
        ("upstream_401", 502),
        ("upstream_error", 502),
        ("unknown_entry", 404),
    ],
)
async def test_b_proxy_maps_failures_without_leaking_signed_url(
    hass: Any,
    hass_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: tuple[str, int],
) -> None:
    setup, expected = case
    entry = _entry()
    caplog.set_level(logging.DEBUG, logger="custom_components.tonewatch")
    minter = Minter()
    coordinator = _coordinator(hass, entry, minter)
    session = Session()
    request_info = aiohttp.RequestInfo(
        URL(f"{BASE}/api/sources/north/live-url"), "POST", CIMultiDictProxy(CIMultiDict())
    )
    if setup.startswith("mint_") and setup[5:].isdigit():
        minter.error = aiohttp.ClientResponseError(request_info, (), status=int(setup[5:]))
    elif setup == "mint_garbage":

        async def garbage(_method: str, _path: str, **_kwargs: Any) -> Any:
            return ["not", "a", "dict"]

        coordinator._async_api_json = garbage
    elif setup == "mint_other_host":
        minter.url_override = "http://elsewhere.example/api/sources/north/live.mp3?t=v1.X"
    elif setup.startswith("upstream_") and setup[9:].isdigit():
        session.upstream_status = int(setup[9:])
    elif setup == "upstream_error":
        session.get_error = aiohttp.ClientConnectionError("signed URL text v1.1900000000.nonce0")
    path = "/api/tonewatch/live/live-entry/north"
    if setup == "unknown_entry":
        path = "/api/tonewatch/live/other-entry/north"
    await _http(hass, monkeypatch, session)
    client = await hass_client()
    response = await client.get(path)
    assert response.status == expected
    text = await response.text()
    assert "v1.1900000000" not in text
    assert "v1.1900000000" not in caplog.text
    assert "elsewhere.example" not in str(session.get_calls)
    assert all(upstream.closed.is_set() for upstream in session.upstreams)


# HA's KEY_AUTHENTICATED is still a plain str; aiohttp 3.13+ warns on str request keys.
@pytest.mark.filterwarnings("ignore::aiohttp.web_exceptions.NotAppKeyWarning")
async def test_b_proxy_requires_home_assistant_auth(hass: Any, entry: MockConfigEntry) -> None:
    minter = Minter()
    _coordinator(hass, entry, minter)
    view = media_source.ToneWatchLiveView(hass)
    request = make_mocked_request("GET", "/api/tonewatch/live/live-entry/north")
    request[KEY_AUTHENTICATED] = False
    with pytest.raises(web.HTTPUnauthorized):
        await view.get(request, entry.entry_id, "north")
    assert minter.issued == []


async def test_h_live_url_never_in_entity_state(
    hass: Any,
    hass_client: Any,
    entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = {
        "tonesets": [{"id": "ems", "name": "EMS"}],
        "sources": [{"id": "north", "name": "North"}],
        "configured_sources": [{"id": "north", "name": "North", "live_stream_enabled": True}],
        "health": {"north": True},
        "events": [],
        "last_event": None,
        "by_type": {},
        "recording_events": {},
        "active_calls": {},
    }

    async def start(self: Any) -> None:
        self.latest_state = state
        self.async_set_updated_data(state)

    monkeypatch.setattr(api.ToneWatchCoordinator, "async_start", start)
    minter = Minter()
    monkeypatch.setattr(
        api.ToneWatchCoordinator, "_async_api_json", lambda _self, *a, **k: minter(*a, **k)
    )
    session = Session()
    await _http(hass, monkeypatch, session)
    await hass.config.async_update(internal_url="http://ha.local:8123")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    played: list[dict[str, Any]] = []

    async def play_media(call: Any) -> None:
        played.append(dict(call.data))

    hass.services.async_register("media_player", "play_media", play_media)
    await hass.services.async_call(
        DOMAIN,
        "play_live",
        {"source_id": "north", "media_player": "media_player.kitchen"},
        blocking=True,
    )
    client = await hass_client()
    response = await client.get("/api/tonewatch/live/live-entry/north")
    assert response.status == 200
    await response.content.readany()
    response.close()
    await asyncio.wait_for(session.upstreams[0].closed.wait(), timeout=5)
    await coordinator._handle_message(
        {
            "type": "ToneDetected",
            "data": {
                "call_id": "33333333-3333-4333-8333-333333333333",
                "toneset_id": "ems",
                "source_id": "north",
                "agency": {"id": "metro", "name": "Metro", "kind": "fire", "lat": 1.0, "lon": 2.0},
            },
        }
    )
    await hass.async_block_till_done()

    assert minter.issued
    states = str([item.as_dict() for item in hass.states.async_all()])
    assert any(item.domain == "geo_location" for item in hass.states.async_all())
    for token in minter.issued:
        assert token not in states
        assert token not in str(played)
    assert "live.mp3" not in states
    assert "?t=" not in states
    assert TOKEN not in states


class FiniteUpstream(Upstream):
    async def iter_any(self) -> AsyncIterator[bytes]:
        yield b"\xff\xfb"
        yield b"\x00"


@pytest.mark.parametrize("ending", ["client_reset", "upstream_ended"])
async def test_b_proxy_closes_upstream_without_handler_cancellation(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Cover servers that report a gone client as a write error, not a cancellation."""
    minter = Minter()
    _coordinator(hass, entry, minter)
    session = Session()
    if ending == "upstream_ended":
        upstream: Upstream = FiniteUpstream()
    else:
        upstream = Upstream()

        async def write(_self: web.StreamResponse, _data: bytes) -> None:
            raise ConnectionResetError

        monkeypatch.setattr(web.StreamResponse, "write", write)

    session.fixed = upstream
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: session)
    view = media_source.ToneWatchLiveView(hass)
    request = make_mocked_request("GET", "/api/tonewatch/live/live-entry/north")
    request[KEY_AUTHENTICATED] = True
    response = await view.get(request, entry.entry_id, "north")
    assert response.status == 200
    assert upstream.closed.is_set()
    assert len(minter.issued) == 1


BAD_SOURCE_IDS = [
    "..",
    ".",
    "North",
    "north/..",
    "north%2F..",
    "-north",
    "north-",
    "n\u00f6rth",
    "",
]


@pytest.mark.parametrize("source_id", BAD_SOURCE_IDS)
async def test_live_proxy_rejects_dot_segment_source_ids(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch, source_id: str
) -> None:
    """A source id that is not a slug never reaches the minting request."""
    minter = Minter()
    _coordinator(hass, entry, minter)
    session = Session()
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: session)
    view = media_source.ToneWatchLiveView(hass)
    request = make_mocked_request("GET", "/api/tonewatch/live/live-entry/x")
    request[KEY_AUTHENTICATED] = True
    with pytest.raises(web.HTTPNotFound):
        await view.get(request, entry.entry_id, source_id)
    assert minter.issued == []
    assert session.get_calls == []


@pytest.mark.parametrize("source_id", BAD_SOURCE_IDS)
async def test_live_media_rejects_source_ids_that_are_not_slugs(
    hass: Any, entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch, source_id: str
) -> None:
    _coordinator(hass, entry, Minter())
    session = Session()
    monkeypatch.setattr(media_source, "async_get_clientsession", lambda _hass, **_kwargs: session)
    with pytest.raises(Unresolvable):
        await media_source.ToneWatchMediaSource(hass).async_resolve_media(
            MediaSourceItem(hass, DOMAIN, f"live/live-entry/{source_id}", None)
        )
    assert session.head_calls == []


async def test_live_folder_skips_sources_whose_ids_are_not_slugs(
    hass: Any, entry: MockConfigEntry
) -> None:
    coordinator = api.ToneWatchCoordinator(hass, entry)

    async def config(_method: str, _path: str, **_kwargs: Any) -> Any:
        return {
            "live_stream": {"enabled": True},
            "sources": [{"id": "north"}, {"id": ".."}, {"id": "Upper"}, {"id": 7}],
        }

    coordinator._async_api_json = config
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    live = await media_source.ToneWatchMediaSource(hass).async_browse_media(
        MediaSourceItem(hass, DOMAIN, "instance/live-entry/live", None)
    )
    assert [child.identifier for child in live.children or []] == ["live/live-entry/north"]


async def test_live_requests_follow_the_verify_ssl_setting(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="tls-entry",
        version=2,
        data={
            "host": "tonewatch.local",
            "port": 8443,
            "api_token": TOKEN,
            "ssl": True,
            "verify_ssl": False,
        },
    )
    _coordinator(hass, entry, Minter())
    session = Session()
    verify: list[bool] = []

    def get_session(_hass: Any, *, verify_ssl: bool = True) -> Session:
        verify.append(verify_ssl)
        return session

    monkeypatch.setattr(media_source, "async_get_clientsession", get_session)
    await media_source.ToneWatchMediaSource(hass).async_resolve_media(
        MediaSourceItem(hass, DOMAIN, "live/tls-entry/north", None)
    )
    assert session.head_calls[0][0] == "https://tonewatch.local:8443/api/sources/north/live.mp3"
    assert verify == [False]
