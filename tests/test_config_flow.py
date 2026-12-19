"""Config flow contract tests using Home Assistant's test harness."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import aiohttp
import pytest
from homeassistant.config_entries import (
    SOURCE_HASSIO,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from pytest_homeassistant.common import MockConfigEntry

from custom_components.tonewatch import api, config_flow
from custom_components.tonewatch.const import (
    CONF_API_TOKEN,
    CONF_INCLUDE_INCIDENT_ADDRESS,
    CONF_INSTANCE_ID,
    CONF_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


class FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


class FakeSession:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.calls: list[tuple[str, Mapping[str, str]]] = []
        self.verify_ssl: list[bool] = []

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((url, kwargs["headers"]))
        return FakeResponse(self.status)


class FailingSession:
    def get(self, _url: str, **_kwargs: Any) -> Any:
        raise aiohttp.ClientConnectionError("offline")


@pytest.fixture
def fake_session(monkeypatch: pytest.MonkeyPatch) -> FakeSession:
    session = FakeSession()

    def get_session(_hass: Any, *, verify_ssl: bool = True) -> FakeSession:
        session.verify_ssl.append(verify_ssl)
        return session

    monkeypatch.setattr(config_flow, "async_get_clientsession", get_session)
    return session


@pytest.fixture
def no_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a flow reload its entry without connecting to ToneWatch."""

    async def start(_self: Any) -> None:
        return None

    monkeypatch.setattr(api.ToneWatchCoordinator, "async_start", start)


async def _user_flow(hass: Any) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] == "form"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "tonewatch.local", CONF_PORT: 8099, CONF_API_TOKEN: "token"},
    )


async def test_user_success_uses_bearer_and_default_port(
    hass: Any, fake_session: FakeSession
) -> None:
    result = await _user_flow(hass)
    assert result["type"] == "create_entry"
    assert result["data"] == {
        CONF_HOST: "tonewatch.local",
        CONF_PORT: 8099,
        CONF_API_TOKEN: "token",
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
    }
    assert result["version"] == 2
    assert fake_session.calls[0] == (
        "http://tonewatch.local:8099/api/devices",
        {"Authorization": "Bearer token"},
    )
    assert fake_session.verify_ssl == [True]


@pytest.mark.parametrize("verify_ssl", [True, False])
async def test_ssl_option_uses_https_and_wss(
    hass: Any, fake_session: FakeSession, verify_ssl: bool
) -> None:
    """With ssl on, the token is only ever sent over HTTPS and WSS."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "tonewatch.local",
            CONF_PORT: 8443,
            CONF_API_TOKEN: "token",
            CONF_SSL: True,
            CONF_VERIFY_SSL: verify_ssl,
        },
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_SSL] is True
    assert result["data"][CONF_VERIFY_SSL] is verify_ssl
    assert fake_session.calls[0][0] == "https://tonewatch.local:8443/api/devices"
    assert fake_session.verify_ssl == [verify_ssl]
    entry = MockConfigEntry(domain=DOMAIN, version=2, data=result["data"])
    coordinator = api.ToneWatchCoordinator(hass, entry)
    assert coordinator.base_url == "https://tonewatch.local:8443"
    assert coordinator.websocket_url == "wss://tonewatch.local:8443/api/ws"
    assert coordinator.verify_ssl is verify_ssl


async def test_url_building_brackets_ipv6_and_follows_ssl(hass: Any) -> None:
    plain = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "fd00::5", CONF_PORT: 8099})
    secure = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "fd00::5", CONF_PORT: 8443, CONF_SSL: True}
    )
    plain_coordinator = api.ToneWatchCoordinator(hass, plain)
    secure_coordinator = api.ToneWatchCoordinator(hass, secure)
    assert plain_coordinator.base_url == "http://[fd00::5]:8099"
    assert plain_coordinator.websocket_url == "ws://[fd00::5]:8099/api/ws"
    assert plain_coordinator.verify_ssl is True
    assert secure_coordinator.base_url == "https://[fd00::5]:8443"
    assert secure_coordinator.websocket_url == "wss://[fd00::5]:8443/api/ws"


@pytest.mark.usefixtures("no_setup")
async def test_version_1_entry_migrates_to_plain_http_defaults(hass: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        data={CONF_HOST: "tonewatch.local", CONF_PORT: 8099, CONF_API_TOKEN: "token"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 2
    assert entry.data == {
        CONF_HOST: "tonewatch.local",
        CONF_PORT: 8099,
        CONF_API_TOKEN: "token",
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
    }


@pytest.mark.usefixtures("no_setup")
async def test_entry_from_a_newer_version_is_not_migrated(hass: Any) -> None:
    entry = MockConfigEntry(domain=DOMAIN, version=3, data={CONF_HOST: "tonewatch.local"})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.version == 3


@pytest.mark.parametrize(("status", "error"), [(500, "cannot_connect"), (401, "invalid_auth")])
async def test_user_validation_errors(
    hass: Any,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    error: str,
) -> None:
    session = FakeSession(status)
    monkeypatch.setattr(config_flow, "async_get_clientsession", lambda _hass, **_kwargs: session)
    result = await _user_flow(hass)
    assert result["type"] == "form"
    assert result["errors"] == {"base": error}


async def test_user_unreachable_host_is_reported(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        config_flow, "async_get_clientsession", lambda _hass, **_kwargs: FailingSession()
    )
    result = await _user_flow(hass)
    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_zeroconf_discovery_confirm_and_duplicate(
    hass: Any, fake_session: FakeSession
) -> None:
    info = {"host": "192.0.2.10", "port": 8099, "properties": {b"instance_id": b"stable-1"}}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "zeroconf"}, data=info
    )
    assert result["step_id"] == "zeroconf_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_TOKEN: "token"}
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_INSTANCE_ID] == "stable-1"
    assert fake_session.calls
    entry = MockConfigEntry(domain=DOMAIN, data=result["data"])
    entry.add_to_hass(hass)
    duplicate = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "zeroconf"}, data=info
    )
    assert duplicate["type"] == "abort"
    assert duplicate["reason"] == "already_configured"


async def test_zeroconf_rediscovery_does_not_redirect_token(
    hass: Any, fake_session: FakeSession
) -> None:
    """Another LAN host announcing a known instance id must not receive its token."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="stable-1",
        data={
            CONF_HOST: "old.local",
            CONF_PORT: 8099,
            CONF_API_TOKEN: "token",
            CONF_INSTANCE_ID: "stable-1",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "zeroconf"},
        data={"host": "192.0.2.66", "port": 8100, "properties": {b"instance_id": b"stable-1"}},
    )
    await hass.async_block_till_done()
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "old.local"
    assert entry.data[CONF_PORT] == 8099
    assert fake_session.calls == []


async def test_hassio_rediscovery_follows_the_supervisor_address(hass: Any) -> None:
    """Supervisor discovery is not from the LAN, so a known add-on may move."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="addon-1",
        data={CONF_HOST: "old-addon", CONF_PORT: 8099, CONF_API_TOKEN: "token"},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_HASSIO},
        data={"config": {CONF_HOST: "new-addon", CONF_PORT: 8100, CONF_INSTANCE_ID: "addon-1"}},
    )
    await hass.async_block_till_done()
    assert result["type"] == "abort"
    assert entry.data[CONF_HOST] == "new-addon"
    assert entry.data[CONF_PORT] == 8100


async def test_zeroconf_confirm_offers_https(hass: Any, fake_session: FakeSession) -> None:
    info = {"host": "192.0.2.10", "port": 8443, "properties": {b"instance_id": b"tls-1"}}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "zeroconf"}, data=info
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_TOKEN: "token", CONF_SSL: True}
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_SSL] is True
    assert result["data"][CONF_VERIFY_SSL] is True
    assert fake_session.calls[0][0] == "https://192.0.2.10:8443/api/devices"


async def test_hassio_discovery_confirm(hass: Any, fake_session: FakeSession) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_HASSIO},
        data={"config": {CONF_HOST: "tonewatch", CONF_PORT: 8099}},
    )
    assert result["step_id"] == "hassio_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_TOKEN: "token"}
    )
    assert result["type"] == "create_entry"
    assert result["title"] == "ToneWatch add-on"
    assert result["data"][CONF_SSL] is False
    assert result["data"][CONF_VERIFY_SSL] is True
    assert fake_session.calls


async def test_hassio_duplicate_falls_back_to_host_and_port(
    hass: Any, fake_session: FakeSession
) -> None:
    existing = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "tonewatch", CONF_PORT: 8099})
    existing.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_HASSIO},
        data={"config": {CONF_HOST: "tonewatch", CONF_PORT: 8099}},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_TOKEN: "token"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"
    assert fake_session.calls


@pytest.mark.usefixtures("no_setup")
async def test_reauth_updates_token(hass: Any, fake_session: FakeSession) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={
            CONF_HOST: "tonewatch.local",
            CONF_PORT: 8443,
            CONF_API_TOKEN: "old",
            CONF_SSL: True,
            CONF_VERIFY_SSL: False,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first = hass.data[DOMAIN][entry.entry_id]
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
        data=entry.data,
    )
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_TOKEN: "new"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data[CONF_API_TOKEN] == "new"
    assert entry.data[CONF_SSL] is True
    assert fake_session.calls[0][0] == "https://tonewatch.local:8443/api/devices"
    assert fake_session.verify_ssl == [False]
    # The entry reloads, so a stopped push connection starts again with the new token.
    assert hass.data[DOMAIN][entry.entry_id] is not first


async def test_reauth_invalid_token_keeps_form(hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "tonewatch.local", CONF_PORT: 8099, CONF_API_TOKEN: "old"},
    )
    entry.add_to_hass(hass)
    session = FakeSession(401)
    monkeypatch.setattr(config_flow, "async_get_clientsession", lambda _hass, **_kwargs: session)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
        data=entry.data,
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_TOKEN: "bad"}
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_auth"}


async def test_reconfigure_updates_connection(hass: Any, fake_session: FakeSession) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "old.local", CONF_PORT: 8099, CONF_API_TOKEN: "old"},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "new.local", CONF_PORT: 8100, CONF_API_TOKEN: "new"},
    )
    assert result["type"] == "abort"
    assert entry.data[CONF_HOST] == "new.local"
    assert entry.data[CONF_PORT] == 8100
    assert entry.data[CONF_API_TOKEN] == "new"
    assert fake_session.calls[0][0] == "http://new.local:8100/api/devices"


@pytest.mark.usefixtures("no_setup")
async def test_reconfigure_can_turn_on_https(hass: Any, fake_session: FakeSession) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={
            CONF_HOST: "tonewatch.local",
            CONF_PORT: 8099,
            CONF_API_TOKEN: "token",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "tonewatch.local",
            CONF_PORT: 8443,
            CONF_SSL: True,
            CONF_VERIFY_SSL: False,
        },
    )
    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_SSL] is True
    assert entry.data[CONF_VERIFY_SSL] is False
    assert entry.data[CONF_API_TOKEN] == "token"
    assert fake_session.calls[0][0] == "https://tonewatch.local:8443/api/devices"
    assert fake_session.verify_ssl == [False]


@pytest.mark.usefixtures("no_setup")
async def test_options_flow_opts_in_to_incident_address(hass: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_HOST: "tonewatch.local", CONF_PORT: 8099, CONF_API_TOKEN: "token"},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    assert result["step_id"] == "init"
    schema = result["data_schema"].schema
    assert next(iter(schema)).default() is False
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={CONF_INCLUDE_INCIDENT_ADDRESS: True}
    )
    assert result["type"] == "create_entry"
    assert entry.options == {CONF_INCLUDE_INCIDENT_ADDRESS: True}
    assert api.ToneWatchCoordinator(hass, entry).include_incident_address is True
