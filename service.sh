#!/bin/bash
set -eu
cd "$(dirname "$0")"
case "${1:-status}" in
  start)
    systemd-run --user --collect --unit=ggold --working-directory="$PWD" --property=Restart=on-failure --property=RestartSec=15 "$PWD/run.sh"
    ;;
  stop|restart|status) systemctl --user "$1" ggold ;;
  logs) journalctl --user -u ggold -n 50 --no-pager ;;
  *) echo "usage: ./service.sh start|stop|restart|status|logs"; exit 1 ;;
esac
