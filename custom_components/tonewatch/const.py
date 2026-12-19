"""Constants for the ToneWatch Home Assistant integration."""

from __future__ import annotations

DOMAIN = "tonewatch"
NAME = "ToneWatch"
DEFAULT_PORT = 8099
CONF_API_TOKEN = "api_token"  # noqa: S105 - this is a configuration key, not a secret.
CONF_INSTANCE_ID = "instance_id"
CONF_HOST = "host"
CONF_PORT = "port"
CONF_SSL = "ssl"
CONF_VERIFY_SSL = "verify_ssl"
DEFAULT_SSL = False
DEFAULT_VERIFY_SSL = True
# Option: also publish the incident address and cross streets on CAD-enriched calls.
CONF_INCLUDE_INCIDENT_ADDRESS = "include_incident_address"
# ToneWatch source ids follow the app's slug pattern.
SOURCE_ID_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
WS_PATH = "/api/ws"
API_VALIDATION_PATH = "/api/devices"
EVENT_TOPICS = ["events"]
PLATFORMS = ["event", "sensor", "binary_sensor", "geo_location", "switch", "button"]
BASE_BACKOFF = 1.0
MAX_BACKOFF = 60.0
# A WebSocket session that stays up at least this long resets the reconnect backoff.
HEALTHY_SESSION_SECONDS = 60.0
# WebSocket close codes ToneWatch uses when it rejects the API token.
WS_AUTH_CLOSE_CODES = frozenset({4401, 4403})
MIN_APP_VERSION = "0.7.0"
DISCONNECT_REPAIR_AFTER = 300.0
EVENT_CALL_TRANSCRIBED = "tonewatch_call_transcribed"
EVENT_CALL_ARCHIVED = "tonewatch_call_archived"
# Transcripts are cut to this many bytes in state attributes; the recorder limit is 16 KiB.
TRANSCRIPT_ATTRIBUTE_MAX_BYTES = 8192
# Transcripts, archive status, and open calls on the map are kept for this many calls.
MAX_TRACKED_CALLS = 50
