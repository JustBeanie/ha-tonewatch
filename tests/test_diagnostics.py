"""Diagnostics and repair issue tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from homeassistant.helpers import issue_registry
from pytest_homeassistant.common import MockConfigEntry

from custom_components.tonewatch import diagnostics, repairs
from custom_components.tonewatch.api import ToneWatchCoordinator
from custom_components.tonewatch.const import DOMAIN, MIN_APP_VERSION

STRINGS = "custom_components/tonewatch/strings.json"


async def test_diagnostics_redacts_all_secrets_and_includes_connection_state(hass: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "host": "tonewatch.local",
            "port": 8099,
            "api_token": "fixture-token",
            "password": "fixture-password",
            "live_secret": "fixture-live-secret",
            "token": "fixture-generic-token",
            "api_key": "fixture-api-key",
        },
    )
    coordinator = ToneWatchCoordinator(hass, entry)
    coordinator.latest_state["tonesets"] = [{"id": "ems"}]
    coordinator.latest_state["sources"] = [{"id": "north"}]
    coordinator.async_set_update_error(RuntimeError("fixture-error"))
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    payload = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    serialized = json.dumps(payload)
    assert "fixture-token" not in serialized
    assert "fixture-password" not in serialized
    assert "fixture-live-secret" not in serialized
    assert "fixture-generic-token" not in serialized
    assert "fixture-api-key" not in serialized
    assert payload["connection_state"] == "disconnected"
    assert payload["tone_set_count"] == 1
    assert payload["source_count"] == 1


async def test_runtime_repairs_create_and_clear_without_diagnostics(
    hass: Any, monkeypatch: Any
) -> None:
    created: list[str] = []
    cleared: list[str] = []
    monkeypatch.setattr(
        repairs.issue_registry,
        "async_create_issue",
        lambda _hass, _domain, issue_id, **_kwargs: created.append(issue_id),
    )
    monkeypatch.setattr(
        repairs.issue_registry,
        "async_delete_issue",
        lambda _hass, _domain, issue_id: cleared.append(issue_id),
    )
    repairs.async_update_repairs(hass, app_version="0.5.0", disconnected_for=301)
    assert set(created) == {repairs.APP_VERSION_ISSUE, repairs.WEBSOCKET_ISSUE}
    repairs.async_update_repairs(hass, app_version="0.7.0", disconnected_for=0)
    assert set(cleared) == {repairs.APP_VERSION_ISSUE, repairs.WEBSOCKET_ISSUE}


@pytest.mark.parametrize(
    ("app_version", "raised"),
    [
        ("0.6.4", True),
        ("0.7.0b1", True),
        ("0.7.0", False),
        ("0.7.1", False),
        ("1.0.0", False),
        (None, False),
    ],
)
async def test_d_version_floor_is_0_7_0(hass: Any, app_version: str | None, raised: bool) -> None:
    assert MIN_APP_VERSION == "0.7.0"
    # Start from a raised issue so clearing is checked too.
    repairs.async_update_repairs(hass, app_version="0.1.0", disconnected_for=0)
    registry = issue_registry.async_get(hass)
    assert registry.async_get_issue(DOMAIN, repairs.APP_VERSION_ISSUE) is not None
    repairs.async_update_repairs(hass, app_version=app_version, disconnected_for=0)
    issue = registry.async_get_issue(DOMAIN, repairs.APP_VERSION_ISSUE)
    assert (issue is not None) is raised
    if issue is not None:
        assert issue.translation_key == repairs.APP_VERSION_ISSUE
        assert issue.translation_placeholders == {
            "minimum_version": "0.7.0",
            "app_version": app_version,
        }


def test_d_repair_text_names_the_new_floor_features() -> None:
    strings = json.loads((Path(__file__).parents[1] / STRINGS).read_text(encoding="utf-8"))
    description = strings["issues"][repairs.APP_VERSION_ISSUE]["description"]
    assert "{minimum_version}" in description
    assert "transcripts" in description
    assert "archive status" in description
