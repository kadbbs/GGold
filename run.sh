#!/bin/bash
set -eu
cd "$(dirname "$0")"
if (( $# > 1 )); then echo 'Usage: ./run.sh [standalone|market|agent]' >&2; exit 2; fi
sync_group() {
    uv sync --locked --python 3.11 --inexact --no-default-groups "$@"
}
if [[ ! -x .venv/bin/python ]]; then
    sync_group
fi
mode=${1:-$(.venv/bin/python -c 'import yaml; print(yaml.safe_load(open("config/settings.yaml")).get("deployment",{}).get("mode","standalone"))')}
case "$mode" in
    standalone) groups=(--group market --group agent) ;;
    market|agent) groups=(--group "$mode") ;;
    *) echo 'Usage: ./run.sh [standalone|market|agent]' >&2; exit 2 ;;
esac
if ! .venv/bin/python - "$mode" <<'PY'
import importlib.util,sys
modules={"standalone":["tqsdk","openai_codex"],"market":["tqsdk"],"agent":["openai_codex"]}
sys.exit(any(importlib.util.find_spec(m) is None for m in modules[sys.argv[1]]))
PY
then
    sync_group "${groups[@]}"
fi
if [[ "$mode" != agent && ( -z "${TQ_USERNAME:-}" || -z "${TQ_PASSWORD:-}" ) ]]; then
    exec /bin/bash -ic 'exec .venv/bin/python -m ggold "$1"' ggold "$mode"
fi
exec .venv/bin/python -m ggold "$mode"
