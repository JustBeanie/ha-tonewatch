"""Constants for the ToneWatch Home Assistant integration."""

from __future__ import annotations

DOMAIN = "tonewatch"
NAME = "ToneWatch"
DEFAULT_PORT = 8099
CONF_API_TOKEN = "api_token"  # noqa: S105 - this is a configuration key, not a secret.
CONF_INSTANCE_ID = "instance_id"
CONF_HOST = "host"
CONF_PORT = "port"
WS_PATH = "/api/ws"
API_VALIDATION_PATH = "/api/devices"
EVENT_TOPICS = ["events"]
PLATFORMS = ["event", "sensor", "binary_sensor", "geo_location", "switch", "button"]
BASE_BACKOFF = 1.0
MAX_BACKOFF = 60.0
MIN_APP_VERSION = "0.7.0"
DISCONNECT_REPAIR_AFTER = 300.0
EVENT_CALL_TRANSCRIBED = "tonewatch_call_transcribed"
EVENT_CALL_ARCHIVED = "tonewatch_call_archived"
# Transcripts are cut to this many bytes in state attributes; the recorder limit is 16 KiB.
TRANSCRIPT_ATTRIBUTE_MAX_BYTES = 8192
# Transcripts and archive status are kept for this many recent calls.
MAX_TRACKED_CALLS = 50
