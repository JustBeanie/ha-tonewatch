# Changelog

## Unreleased

- Play live feeds through an authenticated Home Assistant proxy. A fresh signed stream URL is minted on the server for each playback and never reaches the player, browser, entity state, or log, and the upstream stream is closed when the player disconnects.
- Add the `tonewatch.play_live` action and the `listen_live` blueprint.
- Add `agency_id`, `agency_name`, and `agency_kind` to the `tonewatch_detected` event and tone set event entities when a call has an agency.
- Add a `geo_location` entity for each open call at the responding agency's own location, removed when the call closes.
- Document how ToneWatch's Meshtastic target and Home Assistant's Meshtastic integration relate.
- Add a **Call transcript** event entity and the `tonewatch_call_transcribed` bus event. Tone set event entities show the transcript of their latest call. Long transcripts are shortened in attributes to stay under the recorder's size limit; the bus event always has the full text. Transcripts are never logged.
- Add an **Archived call** event entity and the `tonewatch_call_archived` bus event with per-target archive status, accumulated for each call and also shown on tone set event entities.
- Label recordings moved to an archive target in the Media tab, and explain with a translated error when the archive cannot serve an offloaded recording.
- Require ToneWatch 0.7.0 or newer. The version repair issue now appears below 0.7.0.
- Security fixes:
  - CAD-enriched call events publish only an allowlist of incident fields. The address and cross streets need a new opt-in option, and the incident and transcript attributes are never written to the recorder.
  - Zeroconf rediscovery no longer moves a configured instance to the announced address, so another host on the LAN cannot receive its API token. Use **Reconfigure** to move an instance.
  - Add **Use HTTPS** and **Verify the TLS certificate** settings, so the API token and audio can travel over HTTPS and WSS. Existing entries are migrated and keep plain HTTP.
  - A WebSocket frame that is not valid JSON is skipped instead of stopping the push connection.
  - Live source IDs must match ToneWatch's ID format in the Media tab, the live proxy, and `tonewatch.play_live`.
  - A rejected token during reconnect now stops retrying and starts reauthentication.
  - Reset the reconnect backoff after a healthy session, cap open calls on the map at 50, redact generic `token` and `api_key` keys in diagnostics, and accept only ASCII digits as recording IDs.

## 0.3.0

- Add an instance-aware Home Assistant Media browser for recordings, discovered-tone clips, and live feeds.
- Publish playable recording events after ToneWatch stores the recording and fix the bundled automation blueprints.
- Add discovered-tone and CAD-enrichment events and operational diagnostic entities.
- Add connection reconfiguration, rediscovery address updates, startup retry handling, and periodic health refresh.
- Refresh the repository documentation, security policy, contributor guidance, and artwork.

## 0.2.0

- Add the ToneWatch custom integration with discovery, entities, diagnostics, repairs, and media browsing.
