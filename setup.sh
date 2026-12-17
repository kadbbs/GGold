#!/usr/bin/env bash
# Run from a local checkout. Only source files are uploaded to the analysis host.
set -euo pipefail
umask 077
cd "$(dirname "$0")"

fail() { echo "GGold  $*" >&2; exit 1; }
target() {
    [[ $1 =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*(@[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?$ ]] ||
        fail '请用 用户名@地址 或 SSH 别名，端口请配置在 ~/.ssh/config'
}
# Pass a single argument through the remote login shell without evaluating its contents.
quote() { printf "'%s'" "${1//\'/\'\\\'\'}"; }

prepare() {
    export PATH="$HOME/.local/bin:$PATH"
    export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
    systemctl --user show-environment >/dev/null || fail "请确认 $HOSTNAME 支持用户级 systemd"
    if ! command -v uv >/dev/null; then
        echo "正在 $HOSTNAME 安装 uv"
        curl -fsSL https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
    fi
    if [[ $(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null || true) != yes ]]; then
        loginctl enable-linger "$(id -un)" 2>/dev/null ||
            sudo loginctl enable-linger "$(id -un)" ||
            fail "请在 $HOSTNAME 为当前用户启用 linger，避免退出 SSH 后服务中断"
    fi
}
market_setup() {
    prepare
    local dir="$HOME/.local/share/ggold-market"
    [[ ! -e "$dir" || -f "$dir/.ggold-managed" ]] || fail "已有其他目录 $dir，未覆盖"
    if [[ -f "$dir/.env" ]] || bash -ic 'test -n "$TQ_USERNAME" && test -n "$TQ_PASSWORD"' >/dev/null 2>&1; then
        echo '复用行情机的天勤配置'
        return
    fi
    local username password
    read -r -p '天勤账号（仅保存在行情机）  ' username
    IFS= read -rs -p '天勤密码  ' password
    echo
    [[ -n $username && -n $password ]] || fail '天勤账号和密码不能为空'
    mkdir -p "$dir"
    touch "$dir/.ggold-managed"
    # Double-quoted systemd EnvironmentFile values, with no shell evaluation.
    (
        set -C
        {
            printf 'TQ_USERNAME="%s"\n' "$(printf %s "$username" | sed 's/["\\]/\\&/g')"
            printf 'TQ_PASSWORD="%s"\n' "$(printf %s "$password" | sed 's/["\\]/\\&/g')"
        } >"$dir/.env"
    )
}
agent_setup() {
    local market=$1
    prepare
    mkdir -p var
    if [[ -f var/agent.env ]] && ! grep -Fxq "GGOLD_SSH_TARGET=$market" var/agent.env; then
        fail '已有部署绑定到其他行情机，请先核对 var/agent.env'
    fi
    echo '检查分析机到行情机的 SSH 连接'
    local key="$PWD/var/market_key"
    local -a identity=()
    if [[ -f $key ]]; then identity=(-i "$key"); fi
    local -a opts=(-o ForwardAgent=no -o ConnectTimeout=12 -S none)
    if ! ssh "${opts[@]}" "${identity[@]}" -o BatchMode=yes -o StrictHostKeyChecking=yes "$market" true; then
        echo '请核对行情机指纹。首次连接可能需要输入 SSH 密码。'
        ssh "${opts[@]}" "${identity[@]}" "$market" true
    fi
    if ! ssh "${opts[@]}" "${identity[@]}" -o BatchMode=yes -o StrictHostKeyChecking=yes "$market" true; then
        local answer
        read -r -p '后台需要免密 SSH。创建专用密钥并将公钥添加到行情机？[y/N] ' answer
        [[ $answer == [yY] ]] || fail '未授权安装密钥，退出'
        [[ -f $key ]] || ssh-keygen -q -t ed25519 -N '' -C ggold-market -f "$key"
        ssh-copy-id -i "$key.pub" -o StrictHostKeyChecking=yes "$market"
        identity=(-i "$key")
    fi
    local script
    script="$(declare -f fail prepare market_setup); set -euo pipefail; umask 077; market_setup"
    ssh -tt "${opts[@]}" "${identity[@]}" -o BatchMode=yes -o StrictHostKeyChecking=yes "$market" "bash -c $(quote "$script")"
    echo '检查 Codex 登录'
    uv sync --locked --python 3.11 --no-default-groups --group agent --inexact
    local cli=.venv/lib/python3.11/site-packages/codex_cli_bin/bin/codex
    "$cli" login status || "$cli" login --device-auth
    ./deploy.sh "$market"
}

case "${1:-install}" in
    --agent) target "$2"; agent_setup "$2"; exit ;;
    --help|-h) echo '用法  ./setup.sh [install|web|status|stop]'; exit ;;
    install|web|status|stop) ;;
    *) fail '运行 ./setup.sh --help 查看用法' ;;
esac
action=${1:-install}
record=var/servers
if [[ -f $record ]]; then
    { read -r agent; read -r market; } < "$record"
else
    [[ $action == install ]] || fail '请先运行 ./setup.sh'
    read -r -p '海外分析机 SSH（用户名@地址）  ' agent
    read -r -p '国内行情机 SSH（用户名@地址，需从分析机可达）  ' market
fi
target "$agent"; target "$market"
[[ $agent != "$market" ]] || fail '单机请使用 ./run.sh standalone'
root='~/.local/share/ggold-agent'
case "$action" in
    web)
        echo '连接后访问 http://127.0.0.1:8000 ，按 Ctrl+C 退出'
        exec ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:8000:127.0.0.1:8000 "$agent" ;;
    status|stop) exec ssh "$agent" "cd $root && ./deploy.sh $action" ;;
esac
echo "从本机部署到分析机 $agent 和行情机 $market"
socket_dir=$(mktemp -d)
trap 'ssh -S "$socket_dir/m" -O exit "$agent" 2>/dev/null || true; rmdir "$socket_dir" 2>/dev/null || true' EXIT
ssh -o ForwardAgent=no -M -S "$socket_dir/m" -fNT "$agent"
tar -czf - ggold/*.py ggold/static/*.html ggold/static/*.js ggold/static/*.css config/settings.yaml pyproject.toml uv.lock deploy.sh setup.sh run.sh service.sh |
    ssh -T -S "$socket_dir/m" "$agent" "set -eu; umask 077; if [ -e $root ] && [ ! -f $root/.ggold-managed ]; then echo '分析机已有同名目录，未覆盖'; exit 1; fi; mkdir -p $root; cd $root; touch .ggold-managed; tar -xzf -"
ssh -tt -S "$socket_dir/m" "$agent" "cd $root && ./setup.sh --agent $market"
mkdir -p var
printf '%s\n%s\n' "$agent" "$market" > "$record"
echo '部署完成。运行 ./setup.sh web 查看建议。'
