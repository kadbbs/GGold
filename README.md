# GGold · 双机部署

国内行情机运行天勤，海外分析机运行 Codex、网页和可选的飞书推送。**首次准备好环境后，在分析机执行 `./deploy.sh 用户名@行情机地址` 即可。** 脚本会安装依赖、分发令牌、建立 SSH 隧道并验证行情。

下文以 Ubuntu / Debian 为例。将 `market@market-host` 和 `agent@agent-host` 分别替换为两台机器的 SSH 用户名和地址。使用专用普通用户登录，Codex 有该用户的本机执行权限。请先确认行情许可覆盖两端使用。

## 1. 两台服务器都执行一次

两端需能联网、使用 SSH 和用户级 systemd。已安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 可跳过安装行。

```bash
sudo apt-get update
sudo apt-get install -y curl ca-certificates openssh-client tar nano
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv --version
sudo loginctl enable-linger "$(id -un)"
systemctl --user show-environment >/dev/null && echo "systemd OK"
```

## 2. 国内行情机配置天勤

用部署时的 SSH 用户执行。已在 `~/.bashrc` 中导出两个变量可直接检查。否则用 `nano ~/.bashrc` 在末尾加入以下两行并替换示例值。

```bash
export TQ_USERNAME='你的快期账号'
export TQ_PASSWORD='你的快期密码'
```

```bash
bash -ic 'test -n "$TQ_USERNAME" && test -n "$TQ_PASSWORD" && echo "天勤变量就绪"'
```

这里只检查变量是否存在。行情机无需克隆仓库或登录 Codex。SSH 服务需允许本地端口转发。

## 3. 海外分析机配置 SSH

首次连接时核对行情机指纹。已有可用密钥可跳过生成和复制步骤。非默认端口可在 `~/.ssh/config` 配置别名，下文统一使用该别名。

```bash
test -f ~/.ssh/id_ed25519 || ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519
ssh-copy-id -i ~/.ssh/id_ed25519.pub market@market-host
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes market@market-host 'echo "SSH OK"'
```

密钥生成时若设置口令，需要为后台服务配置可用的密钥代理。不要依赖仅在当前终端有效的 ssh-agent。

## 4. 传送代码并登录 Codex

**在有 v0.2.1 源码的电脑上**，从仓库根目录打包上传。已备好压缩包可只执行 scp。分析机已有包含 `deploy.sh` 的项目可跳过上传和解压。

```bash
mkdir -p var
git archive --format=tar.gz -o var/GGold-v0.2.1.tar.gz HEAD
scp var/GGold-v0.2.1.tar.gz agent@agent-host:~/
```

**在分析机上**，首次安装使用空目录。已登录 Codex 可跳过 `login --device-auth`。设备登录时按终端提示在浏览器中授权。

```bash
mkdir -p ~/GGold
cd ~/GGold
tar -xzf ~/GGold-v0.2.1.tar.gz
uv sync --locked --python 3.11 --no-default-groups --group agent
CODEX=.venv/lib/python3.11/site-packages/codex_cli_bin/bin/codex
"$CODEX" login --device-auth
"$CODEX" login status
```

## 5. 分析机一键启动

```bash
cd ~/GGold
./deploy.sh market@market-host
```

看到 **SSH 已连接，收到 N 个合约** 即表示行情链路已通。交易时段默认每 5 分钟分析，休市时可在网页点「立即分析」验证模型。调用会消耗 Codex 额度。

## 6. 个人电脑打开看板

```bash
ssh -NT -L 127.0.0.1:8000:127.0.0.1:8000 agent@agent-host
```

保持该终端打开，浏览器访问 [http://127.0.0.1:8000](http://127.0.0.1:8000)。关闭终端只会断开看板访问。两台服务器之间的隧道由 GGold 自动维护，无需公网开放 8000、8001、8011。

## 日常操作

以下命令在分析机 `~/GGold` 中执行。修改 [配置](config/settings.yaml) 或更新代码后重新部署。服务可在注销后运行，**服务器重启后仍需执行 `./deploy.sh`**。

| 命令 | 用途 |
| --- | --- |
| `./deploy.sh status` | 查看两端服务 |
| `./deploy.sh stop` | 停止两端并保留数据 |
| `./deploy.sh` | 复用已保存的目标，重新部署两端 |
| `./service.sh logs` | 查看分析端日志 |
| `ssh market@market-host 'cd ~/.local/share/ggold-market && ./service.sh logs'` | 查看行情端日志 |

90 秒内未收到行情时先查两端日志。SSH 失败检查密钥、指纹和 8011 端口占用。行情为空检查天勤凭据和网络。令牌自动保存在两端各自的 `var/` 目录，勿提交或删除。重新部署会同步分析机的配置文件，请勿在 YAML 中写入密钥。

**单机使用**可在同一台机器配置天勤和 Codex 后运行 `./run.sh standalone`。更多说明见 [手动部署、飞书与配置参考](docs/reference.md)。
