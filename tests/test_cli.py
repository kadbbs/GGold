import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cli(tmp_path):
    for name in ("run.sh", "service.sh", "deploy.sh"):
        shutil.copy(ROOT / name, tmp_path)
    for name in ("systemctl", "systemd-run", "journalctl", "uv"):
        tool = tmp_path / name
        tool.write_text("""#!/bin/bash
echo "${0##*/} $*" >> calls
if [[ "$2" == is-active ]]; then exit "$ACTIVE"; fi
""")
        tool.chmod(0o700)
    python = tmp_path / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/bash\necho market\n")
    python.chmod(0o700)

    def run(*args, active=False, script="run.sh", code=0):
        result = subprocess.run(
            ["./" + script, *args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            env={"PATH": f"{tmp_path}:/usr/bin:/bin", "ACTIVE": str(int(not active))},
        )
        assert result.returncode == code, result.stderr
        return result.stdout

    return run


def test_help_and_validation(cli, tmp_path):
    help_text = cli("--help")
    assert "foreground" in help_text and "deploy standalone" in help_text
    assert (
        cli("-h", script="service.sh") == cli("--help", script="deploy.sh") == help_text
    )
    assert cli("stop", "--help") == help_text
    for args in [
        ("start", "bad"),
        ("restart", "agent"),
        ("stop", "extra"),
        ("unknown",),
    ]:
        cli(*args, code=2)
    assert not (tmp_path / "calls").exists()


def test_start_preserves_active_service(cli, tmp_path):
    assert "已在运行" in cli("start", "agent", active=True)
    calls = tmp_path / "calls"
    assert "systemd-run" not in calls.read_text()
    assert "stop" not in calls.read_text()
    cli("start")
    start = calls.read_text().splitlines()[-1]
    assert "systemd-run" in start and "var/market.env" in start
    assert start.endswith("ggold market")
    cli("restart")
    assert calls.read_text().endswith("systemctl --user restart ggold\n")
    cli(script="service.sh")
    assert calls.read_text().endswith("systemctl --user status ggold\n")
