# Offline development

The integration's [async client](custom_components/myicomfort/_client/) and [protocol tests](tests/test_protocol.py) are maintained here. The client derives from the local async rewrite of the MIT-licensed myicomfort 0.7.0 library. The [license](custom_components/myicomfort/_client/LICENSE) accompanies it. The integration needs no separately installed client, external client repository or package publication.

Run from the integration repository root with Python 3.14.2 or a later 3.14 patch. Tests run HA with disposable storage, mocked provider HTTP and outbound sockets disabled.

```sh
uv venv .test --python 3.14
uv pip install --python .test/bin/python homeassistant==2026.12.3 pytest-asyncio pytest-cov pytest-socket ruff mypy
.test/bin/ruff check custom_components scripts tests
.test/bin/ruff format --check custom_components scripts tests
.test/bin/mypy --strict custom_components
.test/bin/python -m pytest --cov=custom_components.myicomfort --cov-report=term-missing --cov-report=json
.test/bin/python scripts/check.py
.test/bin/python scripts/monitor.py
.test/bin/python scripts/check_monitor.py
.test/bin/python scripts/monitor.py --control
.test/bin/python scripts/check_monitor.py --control
```

Repeat in separate environments with homeassistant==2026.8.3, 2026.9.0, 2026.10.4 and 2026.11.0. The coverage check requires over 95% in each module and 100% for config_flow.py. The archive check extracts `dist/myicomfort-monitor.zip` into a temporary directory, starts HA there, exercises sign-in, HTTP status and field-level warnings before entry creation, stale readings and recovery, and asserts the HA and client guards prevent all PUTs. The ZIP is for [observation only](LIVE-TEST.md). The source folder has controls enabled.

With `--control`, the builder packages the unmodified runtime in `dist/myicomfort-control.zip`. The corresponding check runs the integration test suite against that extracted ZIP with synthetic responses and outbound sockets disabled. The default commands still build and test the read-only monitor. See [switching builds](LIVE-TEST.md#switching-builds-on-an-existing-installation) for deployment and rollback.

To reproduce the old behavior independently, use a separate environment from the parent directory. Keep commit 84c1524 available in the integration's history.

```sh
uv venv .ha --python 3.14
uv pip install --python .ha/bin/python homeassistant==2026.10.4 myicomfort==0.7.0 pytest-socket
cd LennoxiComfort
../.ha/bin/python tests/baseline.py
```

[Offline CI](.github/workflows/test.yaml) uses the bundled client and also checks the latest available prerelease or stable HA, HACS and [hassfest](.github/workflows/hassfest.yaml).

## Thermostat artwork

The [iComfort Wi-Fi SVG](artwork/icomfort-wifi.svg) is the editable source. The screen readings are part of the illustration. Both builds ship the four transparent PNGs in [brand/](custom_components/myicomfort/brand/). Keep the SVG outside the installed component.

For future exports, preserve the square canvas for the 256 × 256 and 512 × 512 icons. Trim the clear space above and below the thermostat for the 384 × 249 and 768 × 498 logos. Keep both resolutions at the same aspect ratio. Follow the [Home Assistant brand image guidance](https://contributors.home-assistant.io/core/integrations/brands/).

## Home Assistant compatibility

The integration uses the validation library behind Core's climate schema. Core 2026.8.3 uses Voluptuous. Later tested versions use Probatio. Both get a password selector without a saved default. Core 2026.8 through 2026.10 read the original names for five temperature properties and require boolean results from entry setup and unload. The aliases reuse the same native thermostat values, so HA performs the display conversion once. Core 2026.11 and later use the native property names and exception-based unload. Repair issues are linked to their entry where Core supports the parameter.

The extracted ZIP check exercises the sign-in form, current temperature, a reload with a Celsius thermostat and Fahrenheit display, both range endpoints and blocked writes.

## Cloud failures

Use the simulated provider in [the fixture](tests/conftest.py) to inject faults. [Protocol tests](tests/test_protocol.py) cover service wrappers, alternate spellings, malformed responses, account cooldowns and partial unit reads. [Climate tests](tests/test_climate.py) check that one missed sample can be displayed with `cloud_stale` and that only a fresh response authorizes a write. [Setup tests](tests/test_flow.py) keep YAML positions intact and distinguish unavailable credentials, missing payloads and untrusted mappings. Never simulate failure by disrupting a live account.

## Assumptions to verify before release

The legacy service URLs and full PUT field names come from the tagged client. An explicit Zone_Number in each status row, zero-based numbering, per-unit reads, ordered dual targets, native rounding increments and tie handling, accepted success bodies, gateway-wide Away and the readback window are provisional. Test each provider with authorized equipment before distribution. Do not use mock responses as evidence of a working thermostat. Confirm that account usernames have the assumed case-insensitive identity and gateway IDs cannot be reused across tenants.
