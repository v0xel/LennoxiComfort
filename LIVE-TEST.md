# First iComfort test on Home Assistant Container

This guide is for a new iComfort installation on an existing HA Container. Use **myicomfort-monitor.zip** for this test. It includes the async client, requires no pip install or YAML, and blocks thermostat writes even if HA shows controls. The regular source folder permits writes. The monitor build still signs into the provider, polls the cloud and creates normal HA configuration and registry records.

**Use the latest read-only build.** Check the archive with `shasum -a 256 myicomfort-monitor.zip` on macOS or `sha256sum myicomfort-monitor.zip` on Linux before copying it. The December 25 build for HA 2026.8.3 and later has SHA-256 `3265fc54c2471046e7a23aa08397af60f466ec93e47698ff00c29c4a0338e0c6`. Earlier copies require a newer HA version.

## 1. Prepare the host

1. In HA open **Settings → System → Repairs → ⋮ → System information**. Check the Core version. The minimum is **2026.8.3**. If your container runs 2026.8.3, you can keep that version for this test. For older versions stop before copying.
2. Under **Settings → System → Backups**, make a [backup](https://www.home-assistant.io/common-tasks/general/backups/) and keep it and its recovery key private. Choose a time when a brief HA restart is acceptable. Pause any broad climate automations that might react to new entities.
3. Confirm the thermostat appears in the Lennox iComfort WiFi or AirEase Comfort Sync app. S30 and E30 are unsupported. Note your expected zones and temperatures privately.
4. Transfer `LennoxiComfort/dist/myicomfort-monitor.zip` from this workspace to a working directory on the Docker host using your existing file transfer method. If Docker is already available locally for that host, work directly in the ZIP's directory. Run the following commands in a shell with Docker access. Substitute the actual container name for `homeassistant`.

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

Use this only after verifying the monitor and deciding to enable control. **Existing automations and clients can send real thermostat commands as soon as Core restarts.** Check their targets, retain a backup and save the original monitor ZIP. The December 25 control ZIP has SHA-256 `1e7c228901642e4e002d6361a53a37123124154e036271e908f887de92c5c9d6`. Its 19 files match the monitor except for `myicomfort/_client/__init__.py`. That module sets `READ_ONLY = False`. Both builds have the same version.

For this exact pair, verify the hashes of both ZIPs and compare the installed files against the current ZIP. Stop on any unexpected difference. Extract the destination ZIP in a private directory. Replace only the changed file under `/config/custom_components/myicomfort/_client/` using an atomic rename in that directory. Check all 19 installed files against the destination ZIP. Restart only the HA container. Keep the existing config entry and login. Reloading the entry alone can leave the old Python module in memory.

Check the same climate entity and download entry diagnostics. Expect `read_only: false`, the expected available zones, and zero writes before any commands. Verify that reads advance on the next scheduled poll. Compare the mode, target and fan with the app. A successful startup verifies the build selection. Testing a real command is a separate step.

To return to observation, repeat the switch with the verified monitor ZIP, restart Core and confirm `read_only: true`. This preserves the login and registry. If Core cannot start, restore the verified monitor module in the host's mounted configuration directory before starting Core. Switching builds does not undo any changes already sent to the thermostat.

## 4. Optional separate HA user for direct checks

Only use this if you want direct checks from the Mac running this workspace. An ordinary HA login can still control other devices. The monitor guard protects this integration only. If that access is too broad, stay with the manual report above.

1. As the owner, open [Settings → People → Users](https://www.home-assistant.io/docs/configuration/user-configuration/). Choose **Add user**. If Users is hidden, enable Advanced mode in your profile. Create `icomfort-test` with a unique password. Leave **Administrator off**, enable **Local access only**, and leave the user active. No person, presence tracking, Docker access or vendor account is needed.
2. In a private browser window on the LAN, sign in as that user and verify the account name. For direct API checks, open **Profile → Security → Long-lived access tokens → Create token**. Name it `icomfort-observation`. [These tokens last up to ten years](https://contributors.home-assistant.io/core/internals/auth-api/#long-lived-access-tokens), so revoke this one immediately after testing.
3. On the Mac running this workspace, use the following Terminal command. Paste the token at the hidden prompt only. This creates a private file outside both repositories and refuses to overwrite an existing file.

```sh
python3 - <<'PY'
import getpass, os
from pathlib import Path
folder = Path.home() / ".config" / "icomfort-test"
folder.mkdir(mode=0o700, parents=True, exist_ok=True)
token = getpass.getpass("Temporary HA token (hidden): ").strip()
if not token:
    raise SystemExit("No token supplied")
with os.fdopen(os.open(folder / "ha.token", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
    out.write(token)
PY
```

4. Clear the clipboard. Tell me the reachable HA base URL, the specific `climate.*` entity IDs you approve for observation and that the local token is ready. **Never paste the token into chat.** Prefer your existing trusted HTTPS address. If the Mac cannot reach HA securely, keep the manual report path. Do not open router ports or turn off authentication. The intended [API check](https://contributors.home-assistant.io/core/internals/rest-api/) is limited to GET requests for the named entities. No service calls or changes to the thermostat.
5. Revoke the token under that user's **Profile → Security**, then deactivate or remove the user under **Settings → People → Users**. Delete the private `~/.config/icomfort-test/ha.token` file. Removing this user leaves the integration's cloud login intact.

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
