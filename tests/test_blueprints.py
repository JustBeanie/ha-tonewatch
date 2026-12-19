"""Blueprint schema and placeholder checks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from homeassistant.components.automation.config import (
    ValidationStatus,
    async_validate_config_item,
)
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.util.yaml import load_yaml_dict

BLUEPRINT_DIR = Path(__file__).parents[1] / "blueprints" / "automation" / "tonewatch"


@pytest.mark.parametrize(
    "name", ["play_dispatch_audio.yaml", "notify_with_audio.yaml", "listen_live.yaml"]
)
def test_blueprints_have_valid_inputs_and_no_undefined_placeholders(name: str) -> None:
    text = re.sub(r"!input ([A-Za-z0-9_]+)", r'"!input \1"', (BLUEPRINT_DIR / name).read_text())
    payload: dict[str, Any] = yaml.safe_load(text)
    Blueprint(payload, schema=BLUEPRINT_SCHEMA)
    assert payload["blueprint"]["domain"] == "automation"
    inputs = payload["blueprint"]["input"]
    assert len(inputs) == len(set(inputs))
    body = yaml.safe_dump(payload)
    placeholders = set(re.findall(r"!input ([A-Za-z0-9_]+)", body))
    assert placeholders <= set(inputs)
    if name != "listen_live.yaml":
        assert payload["trigger"][0]["platform"] == "state"


async def test_f_listen_live_loads_and_substitutes_inputs(hass: Any) -> None:
    payload = load_yaml_dict(BLUEPRINT_DIR / "listen_live.yaml")
    blueprint = Blueprint(payload, expected_domain="automation", schema=BLUEPRINT_SCHEMA)
    assert set(blueprint.inputs) == {"start_trigger", "source_id", "media_player"}
    inputs = BlueprintInputs(
        blueprint,
        {
            "use_blueprint": {
                "path": "tonewatch/listen_live.yaml",
                "input": {
                    "start_trigger": [
                        {"trigger": "state", "entity_id": "event.tonewatch_ems", "to": None}
                    ],
                    "source_id": "north",
                    "media_player": "media_player.kitchen",
                },
            }
        },
    )
    inputs.validate()
    config = inputs.async_substitute()
    assert config["triggers"][0]["entity_id"] == "event.tonewatch_ems"
    assert config["actions"][0]["action"] == "tonewatch.play_live"
    assert config["actions"][0]["data"] == {
        "source_id": "north",
        "media_player": "media_player.kitchen",
    }
    validated = await async_validate_config_item(hass, "listen_live", config)
    assert validated is not None
    assert validated.validation_status is ValidationStatus.OK
