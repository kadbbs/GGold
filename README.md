# GGold

在本机运行的国内商品期货研究助手。打开 [本地看板](http://127.0.0.1:8000/) 查看最新建议、历史记录和 GPT 设置的关注条件。在行情有效时可以点击「立即分析」。网页采用 FastAPI 与原生 HTML、CSS、JavaScript，无需前端构建。

## v0.2.0 部署模式

同一仓库可在两台 Linux 服务器上分别运行行情和分析。默认仍为单机。使用 `./run.sh` 时读取 `config/settings.yaml` 的 `deployment.mode`，显式传入的模式优先。本版保留原来的 SQLite 表和研究目录，无需迁移表结构。

| 启动命令 | 所需配置 | 默认监听地址 |
| --- | --- | --- |
| `./run.sh standalone` | 天勤凭据、Codex 登录 | 本机网页 8000、研究 MCP 8001 |
| `./run.sh market` | 天勤凭据、共享行情令牌 | 本机只读行情 MCP 8011 |
| `./run.sh agent` | Codex 登录、共享行情令牌、行情地址 | 本机网页 8000、研究 MCP 8001 |

### 两台机器首次部署

两端使用同一版本，准备 uv 和 Bash，确保系统时间同步。跨机器传输数据前核对行情许可。下面使用 SSH 本地转发，两端都无需把 GGold 端口暴露到公网。

1. 生成一次随机令牌，例如 `openssl rand -hex 32`。通过安全渠道在两端设置相同的 `GGOLD_MARKET_TOKEN`。令牌至少 32 位，不写进 Git。前台可用 `read -rsp 'Market token ' GGOLD_MARKET_TOKEN && export GGOLD_MARKET_TOKEN` 输入。
2. 在行情机设置 `TQ_USERNAME`、`TQ_PASSWORD`，在项目根目录运行以下命令。合约范围只由行情机的 `market` 配置决定。此端不需要 Codex 或飞书账号。

   ```bash
   uv sync --locked --python 3.11 --no-default-groups --group market
   ./run.sh market
   ```

3. 在分析机的单独终端建立并保持隧道，将 `user@market-host` 替换为行情机 SSH 地址。长期运行时需另行管理隧道的重连。

   ```bash
   ssh -NT -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 127.0.0.1:8011:127.0.0.1:8011 user@market-host
   ```

4. 在分析机完成 Codex 登录，设置同一令牌。无需天勤账号。保留 `market_client.url` 默认值 `http://127.0.0.1:8011/mcp`，不要改动本地研究接口 `tq_mcp.url`。如使用 HTTPS，请通过 TLS 反向代理转发到行情机本地 8011，保留 Authorization、重写 Host 为上游本地地址，配置完整的 HTTPS 地址及 /mcp 路径。客户端直连，忽略环境代理，远程明文 HTTP 会被拒绝。

   ```bash
   uv sync --locked --python 3.11 --no-default-groups --group agent
   codex login status
   ./run.sh agent
   ```

5. 在分析机访问 `http://127.0.0.1:8000/api/status`，确认 `market_error` 为空且 `market.total` 大于零。休市时自动调度暂停。可从个人电脑运行 `ssh -NT -L 8000:127.0.0.1:8000 user@agent-host`，再打开本地看板。

行情端只提供 `snapshot`、`history` 两个 MCP 工具。分析端建立连接后同步全部合约，默认每秒拉取增量，定时分析前刷新全量。游标失效或合约变化时重新同步。检测到断线会清空内存行情，默认每 5 秒重连，已发布的报告仍可查看。K 线和 Tick 数据由分析端写入本地 CSV。研究工具、脚本、额外关注、数据库、网页与飞书均在分析端运行。行情端共享令牌与 Codex 本地 MCP 临时令牌相互独立。

迁移单机数据时先停止原服务，备份并将原 `var/` 复制到分析端，保留目录权限。仅恢复可信脚本。若启用按交易日复用会话，新机器可能缺少旧 Codex 线程，建议迁移后先用默认的 `new_each_run`。

### 后台服务

使用 `./service.sh start market` 或 `./service.sh start agent` 启动相应角色。省略模式时沿用 YAML。每台机器同一用户只管理一个 ggold 单元，切换命令行角色时先 stop 再 start。两端 systemd 的环境变量可分别放入项目根目录的 `.env`，每行 `变量名=值`，权限设为 600，勿提交。前台 `run.sh` 使用导出的环境变量，不解析该文件。

## 单机启动与停止

请通过环境变量提供 `TQ_USERNAME` 和 `TQ_PASSWORD`，启动脚本会在缺失变量时加载该环境。首次在其他机器运行时，请准备 uv、Codex 登录和天勤凭据。使用项目根目录执行以下命令。

```bash
uv sync --locked --python 3.11 --no-dev
codex login status
./run.sh
```

前台按 Ctrl+C 停止。也可使用 Linux 用户级 systemd 在后台运行，二者只选其一。

```bash
./service.sh start
./service.sh status
./service.sh logs
./service.sh restart
./service.sh stop
```

后台是临时用户服务，异常退出后会尝试重启。未设置开机自启。注销导致用户服务停止或重启机器后，重新执行 `./service.sh start`。临时服务从用户的交互式 Bash 或 systemd 用户环境读取变量，不会继承只在当前终端临时 export 的变量。若要使用终端临时变量，运行 `./run.sh`。凭据不要放进代码、命令行参数或配置文件。

## 工作方式

- 天勤在独立线程中维护一条行情连接，提供真实行情。用 TqSim 隔离交易账户，服务未实现下单。五家交易场所的未到期商品期货都纳入默认范围。无成交价的合约保留为空值，快照记录覆盖数量。
- 交易时段启动后立即分析，随后按北京时间每 5 分钟的整点刻度触发，包含夜盘。收盘或休市期间常规轮询暂停，手动分析和额外关注可以使用最后可用的行情。交易时段参考合约时段和交易日历，特殊临时停市以实际数据为准。
- 每轮重新发现合约，将快照原子写入 `var/research/market.csv`。Codex Python SDK 启动本机 App Server，通过临时令牌访问 `http://127.0.0.1:8001/mcp`。模型可用本机程序批量分析快照，也能自主查行情、K 线、Tick、历史建议、新闻等。全市场指提供给模型的候选范围，每轮实际深入分析的品种由模型自主决定。记录中的 `mcp_symbols` 只表示 MCP 明细查询，无法统计 Python 脚本读过的每一行。
- GPT 使用当前用户的本机执行权限，可联网、下载软件、创建环境、执行程序和写文件。这种运行方式没有文件系统隔离。启动器从子进程继承环境中移除配置的天勤和飞书变量，仍需注意同用户可读的配置、凭据和不可信代码。使用模型、外部网络和推送前，请核对数据许可。程序默认只向本机提供网页服务。
- 多个触发同时到达时合并为一轮。行情更新异常、无有效价格、分析超时或建议结构不合法时不写入新建议。每次成功发布都保留发布时间和初始快照时间。分析中的结论可能出错或过时，需人工核实。
- `var/watches.sqlite3` 保存历史建议、会话标识和关注。研究脚本及文件保存在 `var/research/`，进程重启后仍保留。通过 MCP 发起的后台研究可跨分析轮次，服务停止时任务结束，日志留在研究目录。

## 配置

修改 [config/settings.yaml](config/settings.yaml) 后重启。每次分析和额外唤醒都可能消耗 Codex 额度。

| 设置 | 作用 |
| --- | --- |
| `market.include_products` | 默认全部。可填 `[SHFE.au, INE.sc]`，排除列表优先 |
| `market.main_only` | 默认 false，true 仅保留主力实际合约 |
| `schedule.interval_minutes` | 常规定时分析的间隔 |
| `schedule.timeout_seconds` | 单次分析时限，默认 270 秒，临近截止前提醒模型收尾 |
| `analysis.model` | 默认沿用已登录 Codex 的模型 |
| `analysis.reasoning_effort` | 盘中默认 low，设为 null 沿用 Codex 配置 |
| `analysis.session` | 默认每轮新会话，per_trading_day 按交易日复用 |
| `analysis.extra_instructions` | 自定义偏好或要求，默认留空 |
| `analysis.max_ideas` | 默认 null，不限制建议数 |
| `watches.enabled` | 是否评估和管理额外关注 |
| `watches.active_outside_sessions` | 是否允许休市期间的额外唤醒 |
| `runtime.background_jobs` | 是否提供 MCP 后台研究接口 |
| `output.feishu.enabled` | 默认 false。配置 FEISHU_WEBHOOK、FEISHU_SIGNING_SECRET 后可开启 |
| `output.feishu.push` | each_run 每轮推送，on_change 仅对内容完全相同的连续成功推送去重 |

## 关注条件

GPT 可以用 set_watch 设定稳定 ID、触发类型、原因和过期时间。list_watches 查看，manage_watch 暂停、恢复和删除。满足条件只唤醒分析，不下单。

- market_update 每秒检查一次最新行情快照，价格、成交量、持仓量及买卖一价支持 gt、lt、ge、le 比较。可能漏掉两次采样之间的瞬时变化。
- at_time 使用带时区的时间，到期触发一次后停用。
- script 运行研究目录中的 Python 文件。脚本需要在 30 秒内向标准输出写一行 JSON，如 `{"match":true,"evidence":"公告已更新"}`。默认每分钟检查，支持逐条覆盖。脚本读取的 market.csv 是最近一次分析的初始快照。
- 持续满足的条件只在从假变真时触发一次。冷却期内的新触发会被忽略。

## 检查

```bash
uv sync --locked --python 3.11
.venv/bin/python -m pytest -q
curl --noproxy '*' http://127.0.0.1:8000/api/status
```

测试使用临时数据库、模拟行情和本地 MCP 客户端。飞书测试不会发送消息。不要在运行研究任务时使用 uv sync 清理运行环境，额外依赖建议安装在研究目录下的独立环境。
