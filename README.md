# Lennox iComfort WiFi and AirEase Comfort Sync

Control manual heating, cooling, fan and Away settings from Home Assistant through the thermostat account you already use. Each gateway appears as a device. Each selected zone has one climate entity. You can monitor several floors together or adjust one room while leaving the others on their current settings.

**Development candidate.** This branch requires Home Assistant 2026.8.3 or later and includes the async client inside the component folder. It has been tested with simulated cloud responses on Core 2026.8.3, 2026.9.0, 2026.10.4, 2026.11.0 and 2026.12.3. Use the [read-only Home Assistant Container guide](LIVE-TEST.md) for a first live test. Keep existing installations on their working release until hardware behavior and migration have been reviewed. The same folder works across the tested versions. HA 2026.8.3 needs no extra packages.

The intended devices are legacy Lennox iComfort WiFi thermostats linked to myicomfort.com and AirEase Comfort Sync thermostats linked to mycomfortsync.com. **S30 and E30 are unsupported.** Internet access and a working provider account are required. The component does not discover local network devices or provide local control.

**Live testing.** On one single-zone Lennox iComfort WiFi installation with HA Container 2026.12.3, readings matched the Lennox app. The owner saw a one-degree target change and both mode changes (Heat → Off → Heat) appear in the app after using HA. All 61 checks during a separate hour of monitoring found the same entity and device. Two earlier lookup misses remain unexplained.

Physical equipment operation, cooling, fan and Away commands, AirEase, multiple zones and YAML migration still need live verification.

## Installation and setup

For development, follow [the offline test instructions](DEVELOPMENT.md). The GitHub repository contains the complete integration, including the [client and license](custom_components/myicomfort/_client/). No separate client installation is needed.

For a control-enabled installation after review, copy the GitHub release’s entire `custom_components/myicomfort` directory into your HA configuration's `custom_components` directory. Include the `_client`, translations and brand folders and restart HA. Use a single installation method.

1. Confirm you can see the intended thermostats in the provider app. Existing YAML users should follow the migration steps below first.
2. In **Settings → Devices & services → Add integration**, search for **iComfort**.
3. Choose **Lennox** or **AirEase**, enter the cloud username and current password, then submit. Use the same provider and username for reauthentication or **Reconfigure**. Each provider and username pair has one entry. A gateway can belong to only one entry.
4. Compare the reported modes, temperatures, gateway and zone numbers with the app. Verify every automation target before enabling control. A new account follows newly discovered gateways and zones. An imported account keeps its explicit selections.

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

## Credits

Built on Jacob Southard's integration and the original work of [Jerome Avondo](https://github.com/ut666/LennoxPy). See the [MIT license](LICENSE).
