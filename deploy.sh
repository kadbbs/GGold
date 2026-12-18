#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
fail() { echo "$*" >&2; exit 1; }
case "${1:-}" in
    -h|--help|help) exec ./run.sh --help ;;
esac
mode=${1:-}
target=${2:-}
case "$mode:$#" in
    standalone:1|market:1|agent:1|agent:2) ;;
    *) fail '用法  ./deploy.sh standalone | market | agent [用户名@行情机地址]' ;;
esac
if [[ $mode == agent ]]; then
    if [[ -z $target && -f var/agent.env ]]; then
        target=$(sed -n 's/^GGOLD_SSH_TARGET=//p' var/agent.env)
    fi
    [[ $target =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*(@[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?$ ]] ||
        fail '请指定行情机的 用户名@地址 或 SSH 别名'
fi
./run.sh preflight
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
    curl -fsSL https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
fi
groups=(--group "$mode")
if [[ $mode == standalone ]]; then groups=(--group market --group agent); fi
uv sync --locked --python 3.11 --no-default-groups "${groups[@]}" --inexact
mkdir -p var
if [[ $mode != agent ]]; then
    if [[ ! -f .env ]] && ! bash -ic 'test -n "$TQ_USERNAME" && test -n "$TQ_PASSWORD"' 2>/dev/null; then
        fail '请先在 ~/.bashrc 或项目 .env 中设置 TQ_USERNAME 和 TQ_PASSWORD'
    fi
fi
if [[ $mode != market ]]; then
    cli=.venv/lib/python3.11/site-packages/codex_cli_bin/bin/codex
    "$cli" login status || "$cli" login --device-auth
fi
if [[ $mode == market ]]; then
    mkdir -p "$HOME/.config/ggold"
    file="$HOME/.config/ggold/market.token"
    if [[ ! -e $file ]]; then
        (set -C; .venv/bin/python -c 'import secrets; print(secrets.token_hex(32))' > "$file")
    fi
    token=$(cat "$file")
elif [[ $mode == agent ]]; then
    key=var/market_key
    [[ -f $key ]] || ssh-keygen -q -t ed25519 -N '' -C ggold-market -f "$key"
    opts=(-S none -o ForwardAgent=no -o ClearAllForwardings=yes -o ConnectTimeout=12)
    fetch() {
        ssh "${opts[@]}" -i "$key" -o IdentitiesOnly=yes -o BatchMode=yes \
            -o StrictHostKeyChecking=yes "$target" 'cat ~/.config/ggold/market.token'
    }
    if ! token=$(fetch 2>/dev/null); then
        echo '首次配对，请核对行情机指纹并登录。将添加专用 SSH 公钥。'
        port=$(.venv/bin/python -c 'import yaml; print(int(yaml.safe_load(open("config/settings.yaml"))["market_server"]["port"]))')
        printf 'restrict,port-forwarding,permitopen="127.0.0.1:%s",command="cat ~/.config/ggold/market.token" %s\n' \
            "$port" "$(ssh-keygen -y -f "$key")" |
            ssh "${opts[@]}" "$target" '
                set -eu
                test -s ~/.config/ggold/market.token || { echo "请先在行情机执行 ./deploy.sh market" >&2; exit 1; }
                umask 077
                mkdir -p ~/.ssh
                IFS= read -r entry
                grep -qxF "$entry" ~/.ssh/authorized_keys 2>/dev/null ||
                    printf "\n%s\n" "$entry" >> ~/.ssh/authorized_keys
            '
        token=$(fetch) || fail 'SSH 免密验证失败，请检查行情机的公钥登录设置'
    fi
fi
if [[ $mode != standalone ]]; then
    [[ $token =~ ^[0-9a-f]{64}$ ]] || fail '行情令牌无效，请检查行情机 ~/.config/ggold/market.token'
    tmp=$(mktemp "var/$mode.env.XXXXXX")
    {
        printf 'GGOLD_MARKET_TOKEN=%s\n' "$token"
        if [[ $mode == agent ]]; then printf 'GGOLD_SSH_TARGET=%s\n' "$target"; fi
    } > "$tmp"
    mv "$tmp" "var/$mode.env"
fi
if [[ $(loginctl show-user "$(id -un)" -p Linger --value) != yes ]]; then
    loginctl enable-linger "$(id -un)" || sudo loginctl enable-linger "$(id -un)"
fi
./run.sh apply "$mode"
echo "本机 $mode 服务已提交启动，运行 ./run.sh logs 查看日志"
