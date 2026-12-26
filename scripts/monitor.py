"""Package the integration. Thermostat writes are disabled by default."""

import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "custom_components" / "myicomfort"
FILES = (
    "__init__.py",
    "climate.py",
    "config_flow.py",
    "const.py",
    "coordinator.py",
    "diagnostics.py",
    "entity.py",
    "icons.json",
    "strings.json",
    "manifest.json",
    "translations/en.json",
    "brand/icon.png",
    "brand/icon@2x.png",
    "brand/logo.png",
    "brand/logo@2x.png",
    "_client/__init__.py",
    "_client/client.py",
    "_client/exceptions.py",
    "_client/models.py",
    "_client/py.typed",
    "_client/LICENSE",
)


def build(target: Path, *, control: bool = False) -> None:
    """Include only known runtime files, never local state or credentials."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if json.loads((SOURCE / "manifest.json").read_text())["requirements"]:
        raise ValueError("Expected a self-contained integration")
    with ZipFile(target, "w") as archive:
        for name in FILES:
            content = (SOURCE / name).read_bytes()
            if name == "_client/__init__.py" and not control:
                content = b'"""Read-only thermostat observation build."""\n\nREAD_ONLY = True\n'
            info = ZipInfo("myicomfort/" + name)
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content, compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--control", action="store_true", help="Enable thermostat writes"
    )
    control = parser.parse_args().control
    variant = "control" if control else "monitor"
    build(ROOT / "dist" / f"myicomfort-{variant}.zip", control=control)
