"""Check the real deploy command without contacting Docker or the server."""
from pathlib import Path
import os
import shutil
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "tools/server-deploy.sh"


def deploy(memory):
    bash = (str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe")
            if os.name == "nt" else shutil.which("bash"))
    if not bash or not Path(bash).exists():
        pytest.skip("Bash is required to check the deployment script")
    env = {**os.environ, "KORZINA_IMAGE": "test-image"}
    for name in ("KORZINA_JOBS_MEMORY_MB", "BASH_ENV", "ENV"):
        env.pop(name, None)
    if memory is not None:
        env["KORZINA_JOBS_MEMORY_MB"] = memory
    return subprocess.run(
        [bash, "-c", """
            docker() { printf 'DOCKER %s\n' "$*" >&2; }
            curl() { return 0; }
            source "$1"
        """, "--", SCRIPT.as_posix()],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=15,
    )


@pytest.mark.parametrize("value, expected", [(None, "2800m"), ("2600", "2600m")])
def test_only_jobs_is_memory_limited(value, expected):
    result = deploy(value)
    assert result.returncode == 0, result.stderr
    runs = [line for line in result.stderr.splitlines()
            if line.startswith("DOCKER run -d --name ")]
    assert len(runs) == 3
    jobs = [line for line in runs if line.startswith("DOCKER run -d --name korzina-jobs ")]
    assert len(jobs) == 1
    assert "--init" in jobs[0]
    assert f"--memory {expected} --memory-swap {expected}" in jobs[0]
    assert "-v korzina-data:/app/data" in jobs[0]
    assert "python -m app.catalog.worker" in jobs[0]
    assert all("--memory" not in line for line in runs if line != jobs[0])


@pytest.mark.parametrize("value", ["0", "-1", "2g", "00100", "invalid"])
def test_invalid_memory_fails_before_docker(value):
    result = deploy(value)
    assert result.returncode != 0
    assert "KORZINA_JOBS_MEMORY_MB" in result.stderr
    assert not any(line.startswith("DOCKER ") for line in result.stderr.splitlines())
