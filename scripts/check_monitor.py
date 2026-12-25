"""Start HA against the extracted monitor archive, away from the working tree."""

import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
with TemporaryDirectory() as tmp:
    work = Path(tmp)
    with ZipFile(ROOT / "dist/myicomfort-monitor.zip") as archive:
        archive.extractall(work / "custom_components")
    tests = work / "tests"
    tests.mkdir()
    shutil.copyfile(ROOT / "tests/conftest.py", tests / "conftest.py")
    shutil.copytree(ROOT / "tests/fixtures", tests / "fixtures")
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
