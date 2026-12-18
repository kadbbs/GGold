#!/bin/bash
set -eu
cd "$(dirname "$0")"

usage() {
    cat <<'HELP'
GGold 用法  ./run.sh <命令> [模式] [行情机地址]

  deploy standalone         单机部署行情和分析
  deploy market             部署行情服务
  deploy agent [user@host]  部署分析服务，首次需指定行情机地址
  start [模式]              后台启动，已有服务运行时保持不变
  restart                   重启现有服务，重新读取配置和 .env
  status                    查看后台服务状态
  logs                      查看最近 50 条服务日志
  stop                      停止后台服务
  foreground [模式]         前台运行，凭证由当前环境提供
  -h, --help                显示帮助

模式可选 standalone、market、agent。省略模式时读取 settings.yaml 的 deployment.mode。
无参数或只传模式时前台运行。deploy 会更新依赖并重新启动服务，可能中断当前分析。
示例  ./run.sh deploy standalone
      ./run.sh start standalone
      ./run.sh status
HELP
}
invalid() {
    echo '参数错误，请运行 ./run.sh --help 查看用法' >&2
    exit 2
}
check_owner() {
    systemctl --user show-environment >/dev/null
    local dir
    dir=$(systemctl --user show ggold -p WorkingDirectory --value 2>/dev/null || true)
    if [[ -n "$dir" && "$dir" != "$PWD" ]]; then
        echo "其他目录已占用 ggold 服务，未更改该服务" >&2
        exit 1
    fi
}

for arg in "$@"; do
    case "$arg" in -h|--help) usage; exit 0 ;; esac
done
case "${1:-}" in
    help) usage; exit 0 ;;
    deploy) shift; exec ./deploy.sh "$@" ;;
    preflight|status|stop|restart|logs)
        (( $# == 1 )) || invalid
        case "$1" in
            logs) exec journalctl --user -u ggold -n 50 --no-pager ;;
            preflight) check_owner; exit 0 ;;
            *) check_owner; exec systemctl --user "$1" ggold ;;
        esac ;;
    start|apply|foreground) action=$1; shift ;;
    standalone|market|agent|"") action=foreground ;;
    *) invalid ;;
esac
(( $# <= 1 )) || invalid
if (( $# )); then
    case "$1" in standalone|market|agent) ;; *) invalid ;; esac
fi
if [[ $action != foreground ]]; then
    check_owner
    if [[ $action == start ]] && systemctl --user is-active --quiet ggold; then
        echo 'GGold 已在运行，保留当前模式和任务。'
        exit 0
    fi
fi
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
    *) invalid ;;
esac

if [[ $action != foreground ]]; then
    if [[ $action == apply ]] && systemctl --user is-active --quiet ggold; then
        systemctl --user stop ggold
    fi
    envfiles=("--property=EnvironmentFile=-$PWD/.env")
    if [[ $mode != standalone ]]; then
        envfiles+=("--property=EnvironmentFile=-$PWD/var/$mode.env")
    fi
    exec systemd-run --user --collect --unit=ggold --working-directory="$PWD" \
        --property=Restart=on-failure --property=RestartSec=15 "${envfiles[@]}" \
        /bin/bash -ic 'exec ./run.sh foreground "$1"' ggold "$mode"
fi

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
