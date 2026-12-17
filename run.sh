#!/bin/bash
set -eu
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
    uv sync --locked --python 3.11 --no-dev
fi
if [[ -z "${TQ_USERNAME:-}" || -z "${TQ_PASSWORD:-}" ]]; then
    exec /bin/bash -ic 'exec .venv/bin/python -m ggold'
fi
exec .venv/bin/python -m ggold
