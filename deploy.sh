#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# -gt 1 || "${1:-}" == "--help" ]]; then
    echo 'Usage: ./deploy.sh [user@host | ssh-alias | status | stop]'
    exit 0
fi
if [[ ! -x .venv/bin/python || ( "${1:-}" != status && "${1:-}" != stop ) ]]; then
    uv sync --locked --python 3.11 --no-default-groups --group agent --inexact
fi
exec .venv/bin/python -m ggold.deploy "$@"
