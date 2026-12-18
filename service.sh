#!/bin/bash
# Compatibility entry point. The old no-argument command displays status.
cd "$(dirname "$0")" || exit 1
if (( $# == 0 )); then set -- status; fi
exec ./run.sh "$@"
