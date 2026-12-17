#!/bin/bash
set -eu
cd "$(dirname "$0")"
check_owner() {
    systemctl --user show-environment >/dev/null
    local dir
    dir=$(systemctl --user show ggold -p WorkingDirectory --value 2>/dev/null || true)
    if [[ -n "$dir" && "$dir" != "$PWD" ]]; then
        echo "其他目录已占用 ggold 服务，未更改该服务" >&2
        exit 1
    fi
}
case "${1:-status}" in
  preflight) check_owner ;;
  start|apply)
    check_owner
    if [[ "$1" == apply ]] && systemctl --user is-active --quiet ggold; then
      systemctl --user stop ggold
    fi
    shift
    envfiles=("--property=EnvironmentFile=-$PWD/.env")
    case "${1:-}" in
      agent|market) envfiles+=("--property=EnvironmentFile=-$PWD/var/$1.env") ;;
    esac
    systemd-run --user --collect --unit=ggold --working-directory="$PWD" \
      --property=Restart=on-failure --property=RestartSec=15 "${envfiles[@]}" \
      /bin/bash -ic 'exec ./run.sh "$@"' ggold "$@"
    ;;
  stop|restart|status) check_owner; systemctl --user "${1:-status}" ggold ;;
  logs) journalctl --user -u ggold -n 50 --no-pager ;;
  *) echo "usage: ./service.sh start [standalone|market|agent] | stop | restart | status | logs"; exit 1 ;;
esac
