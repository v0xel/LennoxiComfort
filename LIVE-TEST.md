# First iComfort test on Home Assistant Container

This guide is for a new iComfort installation on an existing HA Container. Use **myicomfort-monitor.zip** for this test. It includes the async client, requires no pip install or YAML, and blocks thermostat writes even if HA shows controls. The regular source folder permits writes. The monitor build still signs into the provider, polls the cloud and creates normal HA configuration and registry records.

**Use the latest read-only build.** Check the archive with `shasum -a 256 myicomfort-monitor.zip` on macOS or `sha256sum myicomfort-monitor.zip` on Linux before copying it. The December 25 build for HA 2026.8.3 and later has SHA-256 `27c49eb1c2861bb6b7b913fda9defa106707396c5daaa339a4203383f3b0d7e5`. Earlier copies require a newer HA version.

Build the read-only archive from the repository root with `python3 scripts/monitor.py`. The ZIP is generated locally in `dist/`. For the control-enabled archive, see [development and validation](DEVELOPMENT.md).

## 1. Prepare the host

1. In HA open **Settings → System → Repairs → ⋮ → System information**. Check the Core version. The minimum is **2026.8.3**. If your container runs 2026.8.3, you can keep that version for this test. For older versions stop before copying.
2. Under **Settings → System → Backups**, make a [backup](https://www.home-assistant.io/common-tasks/general/backups/) and keep it and its recovery key private. Choose a time when a brief HA restart is acceptable. Pause any broad climate automations that might react to new entities.
3. Confirm the thermostat appears in the Lennox iComfort WiFi or AirEase Comfort Sync app. S30 and E30 are unsupported. Note your expected zones and temperatures privately.
4. Transfer `dist/myicomfort-monitor.zip` from your checkout to a working directory on the Docker host using your existing file transfer method. If Docker is already available locally for that host, work directly in the ZIP's directory. Run the following commands in a shell with Docker access. Substitute the actual container name for `homeassistant`.

```sh
docker ps --format '{{.Names}}  {{.Image}}'
HA=homeassistant
docker inspect --format '{{range .Mounts}}{{println .Destination .RW}}{{end}}' "$HA"
docker exec "$HA" python -c 'from importlib.metadata import version; print(version("homeassistant"))'
```

Look for **/config true**. Stop if that writable persistent mount is missing, if HA uses a different [configuration directory](https://www.home-assistant.io/docs/configuration/), or if the version is too old. Do not post full Docker inspect output.

## 2. Install the monitor build

Use the same shell, in the directory containing the ZIP. This block needs `unzip` and refuses to merge with an existing installation. It checks the read-only flag before and after copying. The [Docker copy](https://docs.docker.com/reference/cli/docker/container/cp/) goes into the persistent mount.

```sh
(
  set -eu
  : "${HA:?Set HA to the container name first}"
  stage=$(mktemp -d)
  unzip -q myicomfort-monitor.zip -d "$stage"
  grep -Fx 'READ_ONLY = True' "$stage/myicomfort/_client/__init__.py"
  docker exec "$HA" sh -c '
    test -f /config/configuration.yaml &&
    mkdir -p /config/custom_components &&
    test ! -e /config/custom_components/myicomfort &&
    test ! -L /config/custom_components/myicomfort
  '
  docker cp "$stage/myicomfort" "$HA:/config/custom_components/"
  docker exec "$HA" test -f /config/custom_components/myicomfort/manifest.json
  docker exec "$HA" grep -Fx 'READ_ONLY = True' /config/custom_components/myicomfort/_client/__init__.py
  docker exec "$HA" python -m homeassistant --script check_config --config /config
  echo "Copy and configuration check passed"
)
```

Only continue if the final success message appears and the [HA configuration check](https://www.home-assistant.io/common-tasks/container/) reports no errors. If the destination already exists, stop and identify its version. Never overwrite an existing controller with this procedure.

```sh
docker restart "$HA"
```

## 3. Authenticate and verify

1. Sign into HA with **your administrator account**. Open **Settings → Devices & services → Add integration** and search for **iComfort**. If absent, refresh the browser, verify the path above and check **Settings → System → Logs** for `myicomfort`.
2. Choose **Lennox** for myicomfort.com or **AirEase** for mycomfortsync.com. Enter the **thermostat cloud username and password** directly into that form. HA stores these for polling. Do not use your HA password here. Do not share either password, logs containing URLs, serials or raw cloud responses.
3. Check that HA creates the expected gateways and zones. Compare temperature, unit, mode and targets with the app. Leave all controls untouched. Allow two 60-second polls. A steady room temperature may stay unchanged.
4. From the integration entry's **⋮** menu, download diagnostics privately. Look inside the integration data for `read_only: true`, increasing `reads`, `writes: 0`, `available: true`, `invalid_zones: 0`, `stale_zones: 0`, `listed: true` and `ambiguous_identity: false`. Compare two samples about 75 seconds apart. If read-only is false, or any mapping is wrong, disable the entry immediately. If any gateway or zone is missing, check the warnings below before proceeding.

**If the cloud stumbles**, a retry can raise `read_retries` even when a reading is current. If `stale_zones` is positive or the climate entity shows `cloud_stale`, wait another polling cycle before comparing values. Report whether the zone recovered. A second miss makes the zone unavailable. Report `incomplete_inventory` if it is true. Leave the provider connection alone during this test.

**If setup fails or a zone is missing**, open **Settings → System → Logs** and search for `iComfort setup`. The component can report a failed request or rejected field before it creates an entry. For example, `HTTP 302 during gateway discovery` indicates a redirect that HA declined to follow. `HTTP 403 during thermostat status` means the cloud refused the status request. Timeouts and network failures also identify the stage. For example, `Zone_Number missing or invalid` means the integration could not establish the zone identity. `Away_Mode missing or unsupported code` means the component could not safely interpret the preset. A warning about `System_Status` leaves the HVAC action unknown. A working gateway can appear while another fails, so compare counts even when sign-in succeeds.

Send only the error shown in the form and the status or field and reason from the iComfort warning. If there is no such warning, say so. Skip downloading diagnostics if HA never created an entry. Keep full logs, account details and screenshots private. Stop if the mapping is unclear.

**First report** — send the Core version, provider, expected and actual zone counts, whether readings agree, and the counters above. This is enough for the first review. No test account is required for that report.

## Switching builds on an existing installation

Use this only after verifying the monitor and deciding to enable control. **Existing automations and clients can send real thermostat commands as soon as Core restarts.** Check their targets, retain a backup and save the original monitor ZIP. The December 25 control ZIP has SHA-256 `e4b0c9bfdea03b98a141a6e1a117f9a9c085f3d35f8b56bb7511e9a2c0573010`. Its 19 files match the monitor except for `myicomfort/_client/__init__.py`. That module sets `READ_ONLY = False`. Both builds have the same version.

For this exact pair, verify the hashes of both ZIPs and compare the installed files against the current ZIP. Stop on any unexpected difference. Extract the destination ZIP in a private directory. Replace only the changed file under `/config/custom_components/myicomfort/_client/` using an atomic rename in that directory. Check all 19 installed files against the destination ZIP. Restart only the HA container. Keep the existing config entry and login. Reloading the entry alone can leave the old Python module in memory.

Check the same climate entity and download entry diagnostics. Expect `read_only: false`, the expected available zones, and zero writes before any commands. Verify that reads advance on the next scheduled poll. Compare the mode, target and fan with the app. A successful startup verifies the build selection. Testing a real command is a separate step.

To return to observation, repeat the switch with the verified monitor ZIP, restart Core and confirm `read_only: true`. This preserves the login and registry. If Core cannot start, restore the verified monitor module in the host's mounted configuration directory before starting Core. Switching builds does not undo any changes already sent to the thermostat.

## 4. Optional API checks

For automated observation, use a dedicated non-admin account and the [Home Assistant REST API](https://contributors.home-assistant.io/core/internals/rest-api/). Read only the selected zone with `GET /api/states/<entity_id>`. An ordinary account may still control other devices. Keep the token private, use a trusted encrypted connection and revoke temporary access after the test. An unchanged state timestamp can mean the readings stayed the same. Use entry diagnostics to check whether cloud polls are succeeding.

## 5. Roll back this fresh install

Remove the iComfort entry from **Settings → Devices & services** if it was created. If HA cannot start, move the component aside first. The following commands assume the same container name variable and **only** the newly installed monitor folder. They retain the folder outside `custom_components` for inspection. If the container is stopped, use the host's mounted configuration directory to make the equivalent move before starting it.

```sh
docker exec "$HA" sh -c '
  grep -Fx "READ_ONLY = True" /config/custom_components/myicomfort/_client/__init__.py &&
  test ! -e /config/myicomfort-monitor-disabled &&
  mv /config/custom_components/myicomfort /config/myicomfort-monitor-disabled
' && docker restart "$HA"
```

Verify HA and the provider app are healthy before resuming automations. Use your backup if needed. No changes have been made to the thermostat by the monitor build.
