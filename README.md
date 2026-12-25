# Lennox iComfort WiFi and AirEase Comfort Sync for Home Assistant

*I used AI tools to help develop and test most of the changes in this fork and to write the documentation below.*

Control a legacy cloud thermostat from a Home Assistant dashboard or automation. Each gateway appears as a device, with one `climate` entity per selected zone. You can set temperatures, change heating and cooling modes, adjust the fan and manage Away mode.

This fork builds on **Jacob Southard’s [LennoxiComfort v3.4.1](https://github.com/thevoltagesource/LennoxiComfort/tree/v3.4.1)** and the earlier work of **[Jerome Avondo](https://github.com/ut666)**. See [project history and credits](#project-history-and-credits) for the original integration, client and contributors.

> **4.0.0-dev.0 · Development build**
>
> Requires Home Assistant Core **2026.8.3 or later**. The source folder enables real thermostat commands. For a first test, use the [read-only Container guide](LIVE-TEST.md). Existing YAML users should review the [migration and rollback steps](#upgrade-from-yaml) before replacing a working installation.

[Setup](#installation-and-setup) · [Dashboard card](#dashboard-card) · [Actions](#actions-and-examples) · [Troubleshooting](#updates-and-troubleshooting) · [Development](DEVELOPMENT.md)

## Compatibility

| Thermostat | Account | Test coverage |
| --- | --- | --- |
| Lennox iComfort WiFi | `myicomfort.com` | One live single-zone installation and simulated responses |
| AirEase Comfort Sync | `mycomfortsync.com` | Simulated responses only |
| Lennox iComfort S30 or E30 | — | Unsupported |

The integration polls the provider over the internet. Confirm that the thermostat appears in the provider app before setup. Local control is unavailable.

## What changed since 3.4.1

| Area | Changes in this fork |
| --- | --- |
| Setup | Sign in once per account in **Devices & services**. Discover gateways and zones, configure names and limits, and update credentials in the UI. Legacy YAML starts a reviewed import. |
| Installation | The asynchronous client ships with the integration. There is no separate Python package to install or publish. |
| Polling | Zones on the same gateway share cloud reads. A brief outage can leave the last reading visible with a stale flag. Other healthy gateways can keep updating. |
| Commands | Before writing, the integration checks the gateway, zone and current settings. It reads the result back from the cloud and avoids repeating a write when the reply is unclear. |
| Troubleshooting | Setup warnings identify the failed request or field. Diagnostics show retries, data age, missing zones and unconfirmed commands. |
| Compatibility | The minimum Core version changed from 2022.12 to 2026.8.3. The legacy `myicomfort` domain and serial-plus-zone unique ID format are retained. |

### What has been tested

On Home Assistant Container **2026.12.3**, one Lennox iComfort WiFi owner confirmed that readings matched the app. A one-degree target change and **Heat → Off → Heat** sent through Home Assistant appeared in the Lennox app. During a separate hour of monitoring, all 61 checks found the same entity and device. Two earlier lookup misses remain unexplained.

The [offline suite](DEVELOPMENT.md) uses simulated cloud responses on Core 2026.8.3, 2026.9.0, 2026.10.4, 2026.11.0 and 2026.12.3. Physical equipment operation, cooling, fan and Away commands, multiple zones, AirEase and migration from a live YAML installation still need verification.

## Installation and setup

1. Back up Home Assistant. For an existing YAML installation, start with [Upgrade from YAML](#upgrade-from-yaml).
2. For **control**, copy the entire [`custom_components/myicomfort`](custom_components/myicomfort/) folder from this checkout into your Home Assistant configuration directory under `custom_components/`. Keep the bundled `_client`, `translations` and `brand` folders. The manifest should be at `<config>/custom_components/myicomfort/manifest.json`. Use one installation method and restart Home Assistant.
3. Open **Settings → Devices & services → Add integration** and search for **iComfort**.
4. Choose **Lennox** or **AirEase**, then enter your thermostat cloud username and password. Use the same provider and username for reauthentication or **Reconfigure**. A gateway can belong to only one entry.
5. Compare the modes, temperatures, gateway and zone numbers with the app before using controls or enabling automations. New accounts follow discovered gateways and zones. Imported accounts keep their explicit selections.

### Zone settings

Open **Configure** and choose the gateway serial and zone. The optional name labels that zone. Existing entity registry names take priority. Clear a temperature limit to restore the default. Disabling a zone omits it from this account's climate platform. Keep at least one available zone enabled.

Enter finite limits in the displayed thermostat unit. The minimum must be lower than the maximum. The default HA limits are 7–35 °C (44.6–95 °F). A single configured limit uses the default for the other side. Limits are converted if the thermostat preference changes. A °F thermostat can have a minimum of 55 and maximum of 90 while HA displays °C. HA converts service temperatures from its display unit. For cross-unit requests the integration rounds only the requested targets to the nearest 0.5 °C or 1 °F in the thermostat unit. For same-unit requests the integration sends the requested precision. If the provider rounds a changed target, HA accepts the nearest 0.5 °C or 1 °F within your limits and displays the confirmed reading. An unchanged old target cannot confirm a different request. Untouched settings must match exactly. These increments are provisional. Choose values inside the equipment's own limits. Hardware step sizes and minimum heat/cool separation beyond strict ordering remain unverified.

## Upgrade from YAML

1. Make a full HA backup including configuration, secrets, registries and the installed component. Record the working HA, component and client versions. Keep the backup private. Pause automations that can write to the thermostat.
2. Record your existing entity IDs, unique IDs, areas, disabled zones and thermostat names. Confirm gateway order in the app. Leave the original YAML in place during the first start.
3. Review the import prompt in **Devices & services**. Each group uses `cloud_svc` (default `lennox`), `username` and `password`. Each row has a required `name`, zero-based `system` and `zone` (both default to 0), and optional native `min_temp` and `max_temp`. Use one password per account. The system index selects a discovered gateway. The zone must match an explicit returned zone number.
4. Confirm only if the displayed names and serial-plus-zone IDs match your earlier records. Cancel on any discrepancy. Inspect **Settings → System → Repairs**, correct the source configuration, and restart. A missing or reordered gateway, mismatched original name, conflicting account or unnumbered zone needs review. There is no fallback to zone zero.
5. Check the original entity IDs, names, limits, areas, disabled flags and automation references. HA can prefix the friendly name with the gateway name. The zone label and registry overrides are retained. Check any templates comparing `friendly_name` and prefer stable entity IDs. Existing IDs retain the form `<serial>z<zone>`. YAML starts an import and never creates a second controller. Repeat imports leave the existing entry intact. Remove the matching YAML rows once all selections are verified, restart twice, and recheck before resuming automations. Use the UI for future changes.

If the cloud is temporarily unreachable during import, HA retries after one minute and doubles the interval up to 15 minutes. A rejected password opens a password prompt. After recovery, review the same account's mappings before confirming. Correct username errors in YAML and restart. An unusable selected gateway blocks the import for that account. An unused gateway does not shift system indexes.

**Rollback.** Stop thermostat automations, disable the new entry, restore the private pre-import backup and the previous compatible HA, integration and dependency versions together. The 3.4.1 baseline used `myicomfort==0.7.0`. Restart, verify registry IDs and ensure there is just one controller before resuming. A synthetic registry restore has been tested. A real installation restore is still required.

## Dashboard card

Add a built-in **Thermostat** card to your dashboard and select the zone’s climate entity. In the card editor, add HVAC modes, fan modes and preset modes. You can also paste this into the manual card editor. Replace `climate.downstairs` with your entity ID.

```yaml
type: thermostat
entity: climate.downstairs
name: Downstairs
show_current_as_primary: false
features:
  - type: climate-hvac-modes
    style: icons
    hvac_modes: ["off", heat, cool, heat_cool]
  - type: climate-fan-modes
    style: dropdown
    fan_modes: [auto, "on", Circulate]
  - type: climate-preset-modes
    style: dropdown
    preset_modes: [none, away]
```

The dial adjusts the target. Select `none` to leave Away before changing temperatures. **Away can affect every zone on the gateway.** The read-only build displays the same controls but blocks writes. To show humidity or flag a stale cloud reading in another card, use the climate entity’s `current_humidity` and `cloud_stale` attributes.

## Actions and examples

Use standard climate actions. Replace the example entity with your own. These examples use HA display units of °F. Set a single target in heat or cool, or supply both range limits in heat/cool. When off, include an active mode in the temperature request. In heat/cool mode the low target must stay below the high target. In a single mode the inactive target can overlap the active target. When a bridge sends both a single target and a range, the effective mode determines which targets are applied.

```yaml
action: climate.set_temperature
target:
  entity_id: climate.downstairs
data:
  hvac_mode: cool
  temperature: 72
```

```yaml
action: climate.set_temperature
target:
  entity_id: climate.downstairs
data:
  hvac_mode: heat_cool
  target_temp_low: 65
  target_temp_high: 78
```

Use `climate.set_hvac_mode` with `heat`, `cool`, `heat_cool` or `"off"`. Use `climate.set_fan_mode` with `auto`, `"on"` or `Circulate`. Use `climate.set_preset_mode` with `away` or `none`. The Away request addresses the gateway. Expect other zones to be affected and verify them in the app. Set Away temperatures at the thermostat. Exit Away before setting mode, fan or targets. A zone with a valid identity and settings can request exit even if a sibling has an invalid reading. Check any unavailable siblings in the app. Entering Away requires valid readings for all returned zones.

```yaml
action: climate.set_preset_mode
target:
  entity_id: climate.downstairs
data:
  preset_mode: none
```

For a morning automation, exit Away and wait for successful completion before requesting a target. Use standard state triggers and conditions to detect unavailable zones or monitor `current_humidity` when reported. There are no custom triggers, conditions or actions. Humidity is read-only. Waiting appears as idle with `system_waiting` true. Emergency heat displays as heat. Temperature and fan changes preserve it. An explicit `climate.set_hvac_mode` action selecting `heat` switches to normal heating. Separate power actions, schedules, humidity control and switching into emergency heat are unavailable.

## Updates and troubleshooting

- **Freshness.** Each gateway polls every 60 seconds. Zones share one read per temperature unit. Account inventory is checked every 15 minutes. A failed GET can retry once, including an empty list, invalid JSON or a temporary authentication failure on a previously working session. Provider cooldowns apply across the account.
- **Brief outages.** If a regular poll fails or drops a zone, HA can show that zone's last confirmed values for one missed poll. The sample must be at most two minutes old when reused. The entity attribute `cloud_stale` becomes true. Automations that need a current reading should check that it is false. A second miss makes the affected zone unavailable. A successful poll restores it automatically. HA never uses a stale sample to verify a command. A reported room temperature can be unknown even when mode and targets are current.
- **Inventory changes.** After one omission the climate entity can still report readings with `gateway_listed` false. A control request immediately checks the account again. If the exact same gateway is listed, HA reads fresh settings and can proceed without waiting for the next 15-minute inventory. If the listing still cannot be verified, the action stops before any write. Two consecutive complete inventories must omit it before HA allows removal. An inventory with malformed gateway rows cannot confirm removal. YAML import stops on ambiguous identities and retries empty cloud responses.
- **Cannot connect.** Check internet access and the provider app. A cloud outage can delay setup. Search **Settings → System → Logs** for `iComfort setup` to see the HTTP status or network failure and whether it occurred during gateway discovery or thermostat status retrieval. Redirects are never followed. When some gateways respond, HA can configure the healthy ones and keep checking the others. An authentication failure affects the entire account. If HA requests authentication, sign in again with the original account. Use **Reconfigure** to change a password before it expires.
- **Missing zones.** Check enabled zones and explicit YAML selections. The integration requires unambiguous zone numbers. A partial row can affect just one zone. When identities conflict, HA can still display unambiguous zones but blocks gateway writes. On known mixed-unit gateways a failed request for one unit can leave the other unit working. Search **Settings → System → Logs** for `iComfort setup` to see the failed field and reason, even if no entry was created. An unknown system status leaves HVAC action unknown while retaining the zone. Check Repairs before deleting any registry records.
- **Rejected or uncertain action.** The integration reads fresh settings before a full write, then checks the resulting cloud state up to three times over at most 15 seconds. It skips confirmed no-ops. A disconnect or unknown reply triggers the same readback without repeating the write. If the result remains uncertain, HA reports an error. Check the app and wall thermostat before retrying. A fresh read must reconcile the change or follow the settling window before another merge. A simultaneous wall edit can still race a full write. Cloud confirmation does not prove the equipment has started.
- **Diagnostics.** Download diagnostics from the entry menu to inspect request and retry counts, sample age, stale zones, inventory gaps, identity conflicts and pending commands. Review the download before sharing. Keep passwords, raw responses, serial numbers and backups private.

## Removal

Pause dependent automations. Remove legacy YAML rows so the import will not restart. Delete the entry in **Devices & services** to remove its entities and associations, then remove the component through HACS or remove the manually installed directory and restart HA. This leaves the cloud account and physical thermostat settings intact.

## Project history and credits

- **Jacob Southard ([@thevoltagesource](https://github.com/thevoltagesource))** created the [original Home Assistant integration](https://github.com/thevoltagesource/LennoxiComfort) and the [myicomfort 0.7.0 Python client](https://github.com/thevoltagesource/myicomfort/tree/v0.7.0). This fork started from integration v3.4.1 (`84c1524`). Its [bundled async client](custom_components/myicomfort/_client/) builds on that client’s protocol and device support.
- **Jerome Avondo ([@ut666](https://github.com/ut666))** laid the groundwork with [LennoxPy](https://github.com/ut666/LennoxPy), an [early Home Assistant climate component](https://github.com/ut666/Homeassistant/tree/master/custom_components/climate) and [Lennox cloud API research](https://github.com/ut666/LennoxThermoPi-II).
- Thanks to **stilldisturbing, Jason Sievert, Tony Carmichael and Fred Martin** for their [contributions to the original integration](https://github.com/thevoltagesource/LennoxiComfort/graphs/contributors), including Home Assistant compatibility, setup documentation, humidity reporting and Away controls.

The [integration license](LICENSE) and [bundled client license](custom_components/myicomfort/_client/LICENSE) retain Jacob Southard’s original MIT copyright notices.
