#!/bin/bash
set -eu
cd "$(dirname "$0")"
case "${1:-status}" in
  start)
    shift
    systemd-run --user --collect --unit=ggold --working-directory="$PWD" \
      --property=Restart=on-failure --property=RestartSec=15 \
      --property="EnvironmentFile=-$PWD/.env" \
      /bin/bash -ic 'exec ./run.sh "$@"' ggold "$@"
    ;;
  stop|restart|status) systemctl --user "${1:-status}" ggold ;;
  logs) journalctl --user -u ggold -n 50 --no-pager ;;
  *) echo "usage: ./service.sh start [standalone|market|agent] | stop | restart | status | logs"; exit 1 ;;
esac
