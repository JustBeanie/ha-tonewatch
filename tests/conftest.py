"""Shared fixtures for the ToneWatch integration tests."""

import pytest
from homeassistant import loader


@pytest.fixture(autouse=True)
def _enable_custom_integrations(request: pytest.FixtureRequest) -> None:
    """Allow the HA harness to discover integrations from this checkout."""
    if "recorder_mock" in request.fixturenames:
        # The recorder database must be prepared before Home Assistant starts.
        request.getfixturevalue("recorder_mock")
    hass = request.getfixturevalue("hass")
    hass.data.pop(loader.DATA_CUSTOM_COMPONENTS, None)
