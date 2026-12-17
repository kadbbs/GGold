# GGold

在自己的电脑上打开终端，只需执行一条命令。准备好两台 Linux 服务器的 SSH 登录地址，**不用分别登录服务器安装程序**。

```bash
bash GGold.sh
```

已有源码时在仓库根目录运行 `./setup.sh` 即可。两种入口各自保存服务器地址，建议一直使用同一种。需要 Bash、OpenSSH 和 tar，Windows 可用 WSL。

1. 依次填写海外分析机、国内行情机的 SSH 地址，例如 `alice@服务器IP`。行情机地址必须能从分析机访问。
2. 核对 SSH 指纹并登录。若两端还不能免密互联，向导会询问是否生成专用密钥并安装公钥。
3. 按提示完成天勤和 Codex 登录。已有登录会复用。看到「SSH 已连接，收到 N 个合约」即表示行情就绪。

## 日常操作

| 单文件安装包 | 源码目录 | 作用 |
|---|---|---|
| `bash GGold.sh web` | `./setup.sh web` | 打开看板通道，访问 [本机看板](http://127.0.0.1:8000/) |
| `bash GGold.sh status` | `./setup.sh status` | 检查两台机器 |
| `bash GGold.sh stop` | `./setup.sh stop` | 停止两端并保留数据 |
| `bash GGold.sh` | `./setup.sh` | 更新或在服务器重启后恢复服务 |

关闭看板通道不会停止分析。默认交易时段每 5 分钟分析一次，消耗 Codex 额度。无自动下单功能。

## 首次安装须知

- 推荐 Ubuntu / Debian，需支持用户级 systemd、Bash、curl、tar 和 SSH 转发。使用普通用户，首次启用 linger 可能需要 sudo。分析机还需 OpenSSH 客户端。脚本会按需安装 uv。
- Codex 在分析机上有当前用户的本机权限。请使用专用账户，确认数据授权允许两端使用。安装目录为两端各自的 `~/.local/share/ggold-agent` 和 `~/.local/share/ggold-market`。
- 天勤账号可复用行情机的 `~/.bashrc`，向导新录入的凭据保存在行情机安装目录下的 `.env`。SSH 专用私钥仅保存在分析机的 `var/market_key`。卸载时请在行情机撤销不再需要的公钥。不要把密码或密钥写入项目配置。
- 仅用一台机器、已有手动部署或需自定义端口时，请看[手动安装](docs/manual.md)和[配置参考](docs/reference.md)。维护者可用 `./scripts/installer.sh` 从当前 Git 提交生成 `var/GGold.sh`。
