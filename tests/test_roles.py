import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_local_roles(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()

    def script(path, body):
        path.write_text("#!/bin/bash\nset -eu\n" + body)
        path.chmod(0o700)

    market, agent = tmp_path / "market", tmp_path / "agent"
    for home in (market, agent):
        repo = home / "checkout"
        repo.mkdir(parents=True)
        shutil.copy(ROOT / "deploy.sh", repo)
        shutil.copytree(ROOT / "config", repo / "config")
        script(repo / "service.sh", 'echo "$*" >> "$HOME/actions"')
    (market / "checkout/.env").write_text("TQ_USERNAME=test\nTQ_PASSWORD=test\n")
    script(tools / "loginctl", "echo yes")
    script(
        tools / "uv",
        """
p=.venv/lib/python3.11/site-packages/codex_cli_bin/bin
mkdir -p "$p" .venv/bin
ln -sf /bin/true "$p/codex"
printf '#!/bin/bash\\nexec "%s" "$@"\\n' "$PYTHON" > .venv/bin/python
chmod +x .venv/bin/python
""",
    )
    script(
        tools / "ssh",
        """
[[ "$*" == *" user@market "* ]]
export HOME="$MARKET"
if [[ "$*" == *BatchMode=yes* ]]; then
    test -s "$HOME/.ssh/authorized_keys"
fi
exec bash -c "${!#}"
""",
    )

    def deploy(home, *args):
        return subprocess.run(
            ["./deploy.sh", *args],
            check=False,
            cwd=home / "checkout",
            timeout=10,
            env={
                "HOME": str(home),
                "MARKET": str(market),
                "PATH": f"{tools}:/usr/bin:/bin",
                "PYTHON": sys.executable,
            },
            capture_output=True,
            text=True,
        )

    assert deploy(agent, "agent", "-oBad").returncode
    for _ in range(2):
        result = deploy(market, "market")
        assert result.returncode == 0, result.stderr
        token = (market / ".config/ggold/market.token").read_text().strip()
        assert (
            market / "checkout/var/market.env"
        ).read_text() == f"GGOLD_MARKET_TOKEN={token}\n"
    actions = (market / "actions").read_text()
    for args in [("agent", "user@market"), ("agent",)]:
        result = deploy(agent, *args)
        assert result.returncode == 0, result.stderr
        assert token not in result.stdout + result.stderr
        env = agent / "checkout/var/agent.env"
        assert (
            env.read_text()
            == f"GGOLD_MARKET_TOKEN={token}\nGGOLD_SSH_TARGET=user@market\n"
        )
        assert env.stat().st_mode & 0o777 == 0o600
    keys = (market / ".ssh/authorized_keys").read_text()
    assert keys.count('permitopen="127.0.0.1:8011"') == 1
    assert (market / "actions").read_text() == actions
    assert (agent / "actions").read_text().count("apply agent") == 2
