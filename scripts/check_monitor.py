"""Start HA against the selected archive, away from the working tree."""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--control", action="store_true", help="Test the control build")
control = parser.parse_args().control
variant = "control" if control else "monitor"
with TemporaryDirectory() as tmp:
    work = Path(tmp)
    with ZipFile(ROOT / "dist" / f"myicomfort-{variant}.zip") as archive:
        for image in (ROOT / "custom_components/myicomfort/brand").glob("*.png"):
            if archive.read(f"myicomfort/brand/{image.name}") != image.read_bytes():
                raise ValueError(f"Packaged artwork differs from {image.name}")
        archive.extractall(work / "custom_components")
    tests = work / "tests"
    tests.mkdir()
    shutil.copyfile(ROOT / "tests/conftest.py", tests / "conftest.py")
    shutil.copytree(ROOT / "tests/fixtures", tests / "fixtures")
    if control:
        shutil.copyfile(ROOT / "README.md", work / "README.md")
        for path in (ROOT / "tests").glob("test_*.py"):
            shutil.copyfile(path, tests / path.name)
    else:
        shutil.copyfile(ROOT / "scripts/monitor_smoke.py", tests / "test_monitor.py")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--disable-socket",
            "--allow-unix-socket",
            "--asyncio-mode=auto",
            "-o",
            "asyncio_default_fixture_loop_scope=function",
            "-q",
            "--tb=short",
        ],
        cwd=work,
        check=True,
    )
