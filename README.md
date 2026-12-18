# GGold

单机部署时，一台 Linux 机器同时运行天勤行情和 Codex 分析。双机部署时，两台机器拉取同一份代码，先启动行情机，再启动分析机。

## 准备代码和凭证

```bash
git clone git@github.com:kadbbs/GGold.git
cd GGold
```

已有仓库在目录内执行 `git pull --ff-only` 即可。使用支持用户级 systemd 的普通账号，准备好 Git、Bash 和 curl，双机部署还需 OpenSSH。脚本自动安装 uv 和本机角色所需的依赖。

需要配置凭证时，在对应机器上复制[环境变量样例](.env.example)。已有 `.env` 会保留。

```bash
cp -n .env.example .env
chmod 600 .env
nano .env
```

单机或行情机填写 `TQ_USERNAME` 和 `TQ_PASSWORD`。单机或分析机仅在启用飞书推送时填写 `FEISHU_WEBHOOK`，并将 `config/settings.yaml` 中的 `output.feishu.enabled` 改为 `true`。仅当机器人开启签名校验时，才需要填写 `FEISHU_SIGNING_SECRET`。

## 单机部署

确认本机可以连接天勤和 Codex，执行以下命令。

```bash
./deploy.sh standalone
```

已有 Codex 登录会自动复用，首次使用按提示登录。行情和分析在同一个后台服务中运行，无需 SSH 配对或行情令牌。打开[本机看板](http://127.0.0.1:8000/) 查看建议。跳过下面的双机步骤。

## 双机部署

### 国内行情机

在 `~/.bashrc` 中导出 `TQ_USERNAME` 和 `TQ_PASSWORD`，或在项目根目录的 `.env` 中填写这两个变量。已有配置可直接运行。

```bash
./deploy.sh market
```

### 海外分析机

把 `user@market-host` 换成能从分析机登录行情机的 SSH 用户名和地址，也可使用 SSH 别名。

```bash
./deploy.sh agent user@market-host
```

首次按提示登录 Codex、核对 SSH 指纹并登录行情机。脚本自动添加专用公钥、同步行情令牌、建立隧道。断线后默认每 5 秒重试。行情端口无需对公网开放。

在分析机打开 [看板](http://127.0.0.1:8000/)。从个人电脑查看时，在电脑上运行 `ssh -NT -L 8000:127.0.0.1:8000 user@agent-host` 并保持连接，再打开看板。

## 日常操作

- 在对应机器执行 `./service.sh status`、`./service.sh logs` 或 `./service.sh stop`。
- 更新或机器重启后，单机执行 `./deploy.sh standalone`。双机部署时，行情机执行 `./deploy.sh market`，分析机执行 `./deploy.sh agent`，已保存的地址会复用。
- 首次启用退出登录后继续运行可能需要 sudo。分析使用当前用户权限，建议使用专用账号。交易时段默认每 5 分钟分析一次，消耗 Codex 额度，无自动下单功能。

单机运行、配置和凭据位置见[配置参考](docs/reference.md)。
