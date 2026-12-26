"""Validate local packaging inputs and unrounded per-module coverage."""

import json
from pathlib import Path
from struct import unpack

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "myicomfort"


def read(path):
    return json.loads(path.read_text())


manifest = read(COMPONENT / "manifest.json")
assert manifest["domain"] == COMPONENT.name
assert manifest["categories"] == ["climate.thermostats_heating"]
assert manifest["iot_class"] == "cloud_polling"
assert manifest["config_flow"] is True
assert manifest["requirements"] == []
for filename in ("client.py", "exceptions.py", "models.py", "py.typed", "LICENSE"):
    assert (COMPONENT / "_client" / filename).is_file()
assert read(COMPONENT / "strings.json") == read(COMPONENT / "translations/en.json")
assert read(ROOT / "hacs.json") == {
    "name": manifest["name"],
    "homeassistant": "2026.8.3",
}
for kind, width, height in (("icon", 256, 256), ("logo", 384, 249)):
    for scale, suffix in ((1, ""), (2, "@2x")):
        image = COMPONENT / f"brand/{kind}{suffix}.png"
        header = image.read_bytes()[:24]
        assert header[:16] == b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR", image
        assert unpack(">II", header[16:]) == (width * scale, height * scale), image
report = read(ROOT / "coverage.json")["files"]
for module in sorted(COMPONENT.rglob("*.py")):
    result = report[module.relative_to(ROOT).as_posix()]["summary"]
    covered, total = result["covered_lines"], result["num_statements"]
    print(f"{module.name} {covered}/{total}")
    if total and (
        covered * 100 <= total * 95
        or module.name == "config_flow.py"
        and covered != total
    ):
        raise SystemExit(f"Coverage below target in {module.name}")
