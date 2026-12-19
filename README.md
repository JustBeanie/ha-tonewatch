![ToneWatch for Home Assistant](docs/banner.svg)

[![CI](https://github.com/JustBeanie/ha-tonewatch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JustBeanie/ha-tonewatch/actions/workflows/ci.yml)
[![Home Assistant 2026.2+](https://img.shields.io/badge/Home%20Assistant-2026.2%2B-2563eb)](https://www.home-assistant.io/)
[![ToneWatch 0.7.0+](https://img.shields.io/badge/ToneWatch-0.7.0%2B-2563eb)](https://github.com/JustBeanie/tonewatch/releases)
[![HACS custom repository](https://img.shields.io/badge/HACS-custom%20repository-41bdf5)](https://www.hacs.dev/docs/publish/integration/)
[![Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-35465f)](LICENSE)
[![cortisol: low](https://img.shields.io/badge/cortisol-low-6B8F71?style=flat&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCI%2BPHBhdGggZmlsbD0iI2ZmZiIgZD0iTTQgMjFjLS42LTYgMi4yLTExLjYgOS0xNC41IDMtMS4zIDUuOC0xLjYgNy0xLjUuNCA0LjgtMS4yIDkuNi01IDEyLjQtMi43IDItNiAyLjYtOC42IDIuMUw0IDIxem0yLjItMi4zYzIuNi0zLjggNi02LjcgMTAuMy04LjgtNC42IDEuMy04LjQgNC4zLTEwLjMgOC44eiIvPjwvc3ZnPg%3D%3D)](CHILL.md)

ToneWatch detects radio paging tones, records the following dispatch, and sends alerts. This custom integration connects a ToneWatch app to Home Assistant over the local API and a push WebSocket. It adds event entities, operational status, and a **ToneWatch** entry in Home Assistant's **Media** tab.

> ToneWatch is a supplemental notification tool, not a certified primary alerting system. Keep an independently supervised and tested path for emergency notifications.

## Get started

You need Home Assistant **2026.2 or newer**, ToneWatch **0.7.0 or newer**, and a ToneWatch API token. The Home Assistant host must be able to reach the ToneWatch API, normally on port `8099`.

1. In HACS, add `https://github.com/JustBeanie/ha-tonewatch` as a **custom integration repository**.
2. Install **ToneWatch** and restart Home Assistant.
3. Open **Settings → Devices & services → Add integration → ToneWatch**.
4. Enter the ToneWatch host, API port, and token, and choose whether to use HTTPS. A discovered local instance or Home Assistant App can also start the setup flow; confirm it with the token.

The integration validates the token before saving. If ToneWatch later rejects the token, Home Assistant stops reconnecting and offers reauthentication; the connection starts again once you enter a new token. For the ToneWatch application itself, see the [app repository](https://github.com/JustBeanie/tonewatch) or [Home Assistant App repository](https://github.com/JustBeanie/ha-addons).

To change the host, port, encryption, or token later, open **Settings → Devices & services → ToneWatch → Reconfigure**. A configured instance is never moved to a new address because of a network announcement: anyone on the LAN can announce an instance's ID, and moving the entry would send its API token to that host. If ToneWatch moves, use **Reconfigure**. The Home Assistant App is the exception, because its address comes from the Supervisor rather than the network, so it follows the App when its internal address changes.

### Encrypted connection

With **Use HTTPS** off, the integration talks to ToneWatch over plain HTTP and WebSocket, so the API token and live audio cross the network unencrypted. That is fine for the Home Assistant App, which uses the Supervisor's internal network, but on a shared LAN serve ToneWatch over TLS, for example behind a reverse proxy, and turn **Use HTTPS** on. The integration then uses HTTPS and secure WebSocket (WSS) for every request. **Verify the TLS certificate** is on by default and uses Home Assistant's certificate store; turn it off only for a self-signed certificate on a network you trust. Entries created before these settings existed keep using plain HTTP until you turn HTTPS on with **Reconfigure**.

## What appears in Home Assistant

| Area | What it provides |
| --- | --- |
| Events | `pre_alert` and `recording_ready` for each tone set, plus discovered tones, CAD-enriched calls, call transcripts, and archived calls. |
| Status | Last call, active call, feed health, CAD feed connectivity and active incidents, alert delivery failures, and optional squelch and storage diagnostics. |
| Controls | A switch to enable each tone set and a button to run its test. |
| Media | Recordings by date, discovered-tone evidence clips, and enabled live feeds, separated by ToneWatch instance. |
| Map | A `geo_location` entity at the responding agency's own location while a call is open. |
| Actions | `tonewatch.play_live` plays a live feed on a media player. |

ToneWatch pushes detection and configuration changes over WebSocket. Health details refresh every minute. Entities become unavailable when the connection is down and recover when it returns. New ToneWatch configurations are reflected after a configuration-change event.

### Media tab

Open **Media → ToneWatch → your instance**. Browse **Recordings** by year, month, and day, open **Discovered tone clips**, or select a feed under **Live feeds**. A feed is listed only when live streaming is enabled in ToneWatch for both the app and that source.

Recordings, clips, and live feeds all pass through an authenticated Home Assistant proxy, so a speaker or browser only needs to reach Home Assistant. The ToneWatch API token stays on the Home Assistant server. For a live feed, Home Assistant asks ToneWatch for a fresh signed stream URL each time playback starts and uses it only on the server. The signed URL is never sent to the player or browser, stored in an entity state or attribute, or written to the log. When the player stops or disconnects, Home Assistant closes the upstream stream so ToneWatch frees the listener slot. ToneWatch checks the signed URL only when the stream opens, so a stream that is already playing continues past the URL's expiry; starting playback again gets a new URL. ToneWatch limits the number of live listeners per source and in total, and refuses new streams when the limit is reached. The Home Assistant App may also show its shared `/media/tonewatch` files as a separate Media folder.

### Live feed action

`tonewatch.play_live` plays a ToneWatch source live on a media player:

```yaml
action: tonewatch.play_live
data:
  source_id: north
  media_player: media_player.kitchen_speaker
```

`source_id` is the ToneWatch source ID. If several ToneWatch instances have a source with the same ID, also set `config_entry_id` to choose the instance. The action fails with an error if the source is unknown, its live stream is disabled, or ToneWatch cannot be reached. Rebroadcasting public-safety radio may be restricted where you live.

### Transcripts and archive status

When ToneWatch transcribes a call, the **Call transcript** event entity fires `call_transcribed`, and the tone set's event entity shows the transcript for its latest call. Both carry the text in a `transcript` attribute together with `call_id`, `engine`, `model`, `language`, and `created_at`. Home Assistant's recorder refuses large attributes, so a long transcript is shortened in attributes, ends with `…`, and sets `transcript_truncated` to `true`. The full text is always in the `tonewatch_call_transcribed` bus event, in its `text` field, along with `call_id`, `engine`, `model`, `language`, `created_at`, `source_id`, `test`, and `drill`. Transcripts can contain names, addresses, and medical details. The integration never writes them to the log, and the `transcript` attribute is never written to Home Assistant's recorder history. The recorder does store bus events, including the full text of `tonewatch_call_transcribed`; to keep transcripts out of history entirely, add that event type to the recorder's `exclude: event_types`.

When ToneWatch uploads a call to an archive target and verifies it, the **Archived call** event entity fires `call_archived` with `call_id`, `target_id`, `target_name`, `target_type`, `object_key`, `bytes_uploaded`, `retention`, and `archived_at`. Its `archive` attribute lists every target the call has reached so far, and the tone set's event entity carries the same `archive` list for its latest call. The `tonewatch_call_archived` bus event has the same fields. Transcripts and archive status are kept for the 50 most recent calls.

In the Media tab, a recording that ToneWatch has moved off local storage is labeled "archived to" its target. It still plays through the same proxy, because ToneWatch fetches it from the archive. If the archive cannot serve it at that moment, the proxy answers with HTTP 409 and a message that names the archive target, so playback fails instead of hanging.

### CAD incident details

When ToneWatch matches a call to a CAD incident, the **CAD-enriched call** event entity fires `call_enriched` with `call_id`, `feed_id`, `incident_id`, and an `incident` attribute. By default `incident` holds only fields that identify and classify the incident without placing it: `feed_id`, `incident_id`, `agency`, `type`, `municipality`, and `received_at`. Any other field ToneWatch sends, such as the address, cross streets, or narrative text, is left out.

If an automation needs the location, open **Settings → Devices & services → ToneWatch → Configure** and turn on **Include incident address and cross streets**. `incident` then also carries `address_clean` and `cross_streets`. Whichever you choose, the `incident` attribute is never written to Home Assistant's recorder history, so CAD details do not outlive ToneWatch's own CAD retention there. The entity's other attributes, such as `call_id`, `feed_id`, and `incident_id`, are recorded as usual.

### Agency data and map entities

When a tone set belongs to a ToneWatch agency, the `tonewatch_detected` bus event and the tone set's event entity carry `agency_id`, `agency_name`, and `agency_kind`. When the call has no agency, these keys are left out rather than set to empty values. Event entities keep their existing `agency` attribute as well.

While a call is open and its agency has a location configured in ToneWatch, Home Assistant shows a `geo_location` entity for that call, so the call appears on the map. The entity's state is the distance from your Home Assistant home location, in your unit system. Its `source` is `tonewatch`, which you can use with the geolocation trigger. Its attributes are `call_id`, `source_id`, `agency_id`, `agency_name`, `agency_kind`, `test`, and `drill`. The point is always the agency's own configured location, never an incident address. The entity is removed when ToneWatch closes the call, when the WebSocket connection drops (a missed close cannot be tracked), and when the integration is unloaded.

## Automations

Import a bundled blueprint by pasting its source URL into **Settings → Automations & scenes → Blueprints → Import blueprint**:

- [Play dispatch audio](blueprints/automation/tonewatch/play_dispatch_audio.yaml) on a selected media player.
- [Notify with audio](blueprints/automation/tonewatch/notify_with_audio.yaml) on a mobile device.
- [Listen live](blueprints/automation/tonewatch/listen_live.yaml): when a trigger you choose fires, play a live feed on a media player through `tonewatch.play_live`.

For the first two, select a ToneWatch event entity for the tone set. Both act on `recording_ready`, after ToneWatch has stored the recording and assigned its playable ID. iOS Companion can attach supported audio; Android receives a link in the notification. Audio attachments have platform and size limits described in the [Companion documentation](https://companion.home-assistant.io/docs/notifications/notification-attachments/).

For a custom automation on Home Assistant 2026.2, trigger on a state change of the event entity and inspect its `event_type` attribute. The state itself is a timestamp, not `recording_ready`:

```yaml
triggers:
  - trigger: state
    entity_id: event.your_tonewatch_tone_set
conditions:
  - condition: template
    value_template: >-
      {{ trigger.to_state is not none
         and trigger.to_state.attributes.get('event_type') == 'recording_ready'
         and trigger.to_state.attributes.get('recording_proxy_url') }}
actions:
  - action: media_player.play_media
    target:
      entity_id: media_player.your_speaker
    data:
      media_content_id: "{{ trigger.to_state.attributes.recording_proxy_url }}"
      media_content_type: audio/mpeg
mode: queued
```

The `tonewatch_detected` event remains available on Home Assistant's event bus for each detection. It contains the call, tone-set, and source IDs, test and drill flags, and the agency fields when the call has an agency. Event entities also carry agency or CAD details when ToneWatch supplies them.

## Meshtastic

There are two ways to get a ToneWatch page onto a Meshtastic mesh. Use one of them for a given mesh, not both, or every page is sent twice.

**ToneWatch's own Meshtastic target (recommended).** ToneWatch publishes the page to a Meshtastic gateway node through the gateway's MQTT JSON downlink. Home Assistant is not involved, so pages still reach the mesh when Home Assistant is down or restarting. The target already handles what a mesh needs: combining stacked tone sets into one message, the 200-byte limit with safe truncation, rate limits, removing every URL, and refusing the public channel unless you confirm it. It needs a gateway with MQTT and JSON enabled (nRF52 hardware does not support JSON) and an MQTT broker that both ToneWatch and the gateway use. See the [ToneWatch Meshtastic guide](https://github.com/JustBeanie/tonewatch/blob/main/docs/guide/meshtastic.md).

**Through Home Assistant.** If your node is already connected to Home Assistant through a Meshtastic integration, such as the community Meshtastic integration available through HACS, an automation can forward ToneWatch events instead. This suits nodes that cannot do the MQTT JSON downlink, such as nRF52 boards. The automation runs only while Home Assistant and its connection to ToneWatch are up, and you take on what the ToneWatch target otherwise does for you. This example uses the integration's `meshtastic.broadcast_channel_message` action:

```yaml
triggers:
  - trigger: state
    entity_id: event.your_tonewatch_tone_set
conditions:
  - condition: template
    value_template: >-
      {{ trigger.to_state is not none
         and trigger.to_state.attributes.get('event_type') == 'pre_alert'
         and not trigger.to_state.attributes.get('test') }}
actions:
  - action: meshtastic.broadcast_channel_message
    data:
      channel: meshtastic.your_private_channel
      message: >-
        TONE {{ trigger.to_state.attributes.get('agency_name') or trigger.to_state.name }}
        {{ now().strftime('%H:%M') }}
      ack: false
mode: queued
```

Keep the message short (Meshtastic allows 200 bytes) and never put a recording or live URL in it: the mesh is readable by anyone with the channel key, and on the default channel by anyone nearby. Add your own rate limit if pages can arrive in bursts, for example with a delay at the end and `mode: single`. Licensed amateur-radio operation forbids encryption and restricts content; follow the rules for your license, region, and band.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Setup cannot connect | Confirm host, port, and that Home Assistant can reach ToneWatch's `/api/devices` endpoint. With **Use HTTPS** on, ToneWatch must be served over TLS on that port, and its certificate must be valid for the host unless certificate verification is off. |
| ToneWatch moved to a new address | Use **Reconfigure** to enter the new host or port. Network rediscovery does not move a configured instance. |
| Invalid token | Create a current ToneWatch API token and complete the reauthentication flow. |
| Entities unavailable | Check the ToneWatch app, network, integration diagnostics, and any Home Assistant repair issue. |
| Media folder empty | Check the selected instance and whether ToneWatch has stored calls or discovered-tone evidence clips. |
| Speaker cannot play | Confirm the player can reach Home Assistant, supports the recording format, and can follow its signed media URL. |
| Live feed missing | Enable global live streaming and the source's live-stream setting in ToneWatch. |
| Live feed stops or will not start | ToneWatch refuses new streams when its live listener limit is reached. Stop another player or raise the limit in ToneWatch. |
| No map entity for a call | Give the tone set's agency a location in ToneWatch. Calls without an agency location have no `geo_location` entity. |

Use **Settings → Devices & services → ToneWatch → Diagnostics** for a redacted connection summary. Do not post API tokens, signed live URLs, recordings, or CAD addresses in public issues. For help, [open an issue](https://github.com/JustBeanie/ha-tonewatch/issues); for vulnerabilities, see [SECURITY.md](SECURITY.md).

## Remove or contribute

Remove the integration under **Settings → Devices & services**. Remove the HACS custom repository if no longer needed. Imported blueprints and automations are separate and must be removed individually. See [CONTRIBUTING.md](CONTRIBUTING.md) for development and pull requests.
