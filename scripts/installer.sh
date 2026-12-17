#!/usr/bin/env bash
# Package only the committed application and its tracked default configuration.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p var
out=var/GGold.sh
cat > "$out" <<'BOOT'
#!/usr/bin/env bash
set -euo pipefail
umask 077
state="${XDG_STATE_HOME:-$HOME/.local/state}/ggold-setup"
mkdir -p "$state"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
line=$(awk '/^__GGOLD_ARCHIVE__$/{print NR+1; exit}' "$0")
tail -n +"$line" "$0" | tar -xzf - -C "$tmp"
ln -s "$state" "$tmp/var"
bash "$tmp/setup.sh" "$@"
exit 0
__GGOLD_ARCHIVE__
BOOT
git archive --format=tar.gz HEAD -- setup.sh deploy.sh service.sh run.sh config/settings.yaml pyproject.toml uv.lock ggold >> "$out"
chmod 700 "$out"
echo "$out"
