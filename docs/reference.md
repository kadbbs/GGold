# 手动部署与配置参考

[返回部署指南](../README.md)

## 三种部署模式

同一仓库可在两台 Linux 服务器上分别运行行情和分析。默认仍为单机。使用 `./run.sh foreground` 或 `./run.sh start` 时读取 `config/settings.yaml` 的 `deployment.mode`，显式传入的模式优先。本版保留原来的 SQLite 表和研究目录，无需迁移表结构。

| 前台启动命令 | 所需配置 | 默认监听地址 |
| --- | --- | --- |
| `./run.sh foreground standalone` | 天勤凭据、Codex 登录 | 本机网页 8000、研究 MCP 8001 |
| `./run.sh foreground market` | 天勤凭据、共享行情令牌 | 本机只读行情 MCP 8011 |
| `./run.sh foreground agent` | Codex 登录、共享行情令牌、行情地址 | 本机网页 8000、研究 MCP 8001 |

### 双机部署与 SSH

[双机启动命令](../README.md)只管理当前机器。行情机在 `~/.config/ggold/market.token` 保存本用户的行情令牌。分析机私钥位于 `var/market_key`，专用公钥写入行情机的 `~/.ssh/authorized_keys`，限制远端命令为读取令牌、本地转发目标为行情端口。停用时可按公钥内容移除对应条目。两端服务分别读取本机 `var/market.env`、`var/agent.env`，请勿提交或分享这些文件。

分析机每 20 秒发送 SSH 保活，连续 3 次未响应会断开。默认每 5 秒重试。本地转发端口取自 `market_client.url`，目标端口取自 `market_server.port`，默认均为 127.0.0.1:8011。两端应保持行情端口一致。查看分析机 `http://127.0.0.1:8000/api/status`，确认 `tunnel` 为 connected、`market_error` 为空且 `market.total` 大于零。

前台运行 `./run.sh` 时自行导出所需环境变量。双机前台模式需要相同的 `GGOLD_MARKET_TOKEN`，分析机通过 `GGOLD_SSH_TARGET` 或 `market_client.ssh_target` 指定 SSH 地址。使用已有 HTTPS 代理时保持 SSH 地址为空，配置 `market_client.url` 为完整的 HTTPS 地址及 /mcp 路径。

行情端只提供 `snapshot`、`history` 两个 MCP 工具。分析端建立连接后同步全部合约，默认每秒拉取增量，定时分析前刷新全量。游标失效或合约变化时重新同步。检测到断线会清空内存行情，默认每 5 秒重连，已发布的报告仍可查看。K 线和 Tick 数据由分析端写入本地 CSV。研究工具、脚本、额外关注、数据库、网页与飞书均在分析端运行。行情端共享令牌与 Codex 本地 MCP 临时令牌相互独立。

迁移单机数据时先停止原服务，备份并将原 `var/` 复制到分析端，保留目录权限。仅恢复可信脚本。若启用按交易日复用会话，新机器可能缺少旧 Codex 线程，建议迁移后先用默认的 `new_each_run`。

## 工作方式

- 天勤在独立线程中维护一条行情连接，提供真实行情。用 TqSim 隔离交易账户，服务未实现下单。五家交易场所的未到期商品期货都纳入默认范围。无成交价的合约保留为空值，快照记录覆盖数量。
- 交易时段启动后立即分析，随后按北京时间每 5 分钟的整点刻度触发，包含夜盘。收盘或休市期间常规轮询暂停，手动分析和额外关注可以使用最后可用的行情。交易时段参考合约时段和交易日历，特殊临时停市以实际数据为准。
- 每轮重新发现合约，将快照原子写入 `var/research/market.csv`。Codex Python SDK 启动本机 App Server，通过临时令牌访问 `http://127.0.0.1:8001/mcp`。模型可用本机程序批量分析快照，也能自主查行情、K 线、Tick、历史建议、新闻等。全市场指提供给模型的候选范围，每轮实际深入分析的品种由模型自主决定。记录中的 `mcp_symbols` 只表示 MCP 明细查询，无法统计 Python 脚本读过的每一行。
- GPT 使用当前用户的本机执行权限，可联网、下载软件、创建环境、执行程序和写文件。这种运行方式没有文件系统隔离。启动器从子进程继承环境中移除配置的天勤和飞书变量，仍需注意同用户可读的配置、凭据和不可信代码。使用模型、外部网络和推送前，请核对数据许可。程序默认只向本机提供网页服务。
- 多个触发同时到达时合并为一轮。行情更新异常、无有效价格、分析超时或建议结构不合法时不写入新建议。每次成功发布都保留发布时间和初始快照时间。分析中的结论可能出错或过时，需人工核实。
- `var/watches.sqlite3` 保存历史建议、会话标识和关注。研究脚本及文件保存在 `var/research/`，进程重启后仍保留。通过 MCP 发起的后台研究可跨分析轮次，服务停止时任务结束，日志留在研究目录。

## 配置

修改 [config/settings.yaml](../config/settings.yaml) 后重启。每次分析和额外唤醒都可能消耗 Codex 额度。

| 设置 | 作用 |
| --- | --- |
| `market.include_products` | 默认全部。可填 `[SHFE.au, INE.sc]`，排除列表优先 |
| `market.main_only` | 默认 false，true 仅保留主力实际合约 |
| `schedule.interval_minutes` | 常规定时分析的间隔 |
| `schedule.timeout_seconds` | 单次分析时限，默认 270 秒，临近截止前提醒模型收尾 |
| `analysis.model` | 默认沿用已登录 Codex 的模型 |
| `analysis.reasoning_effort` | 盘中默认 medium，设为 null 沿用 Codex 配置 |
| `analysis.session` | 默认每轮新会话，per_trading_day 按交易日复用 |
| `analysis.extra_instructions` | 自定义偏好或要求，默认留空 |
| `analysis.max_ideas` | 默认 null，不限制建议数 |
| `watches.enabled` | 是否评估和管理额外关注 |
| `watches.active_outside_sessions` | 是否允许休市期间的额外唤醒 |
| `runtime.background_jobs` | 是否提供 MCP 后台研究接口 |
| `output.feishu.enabled` | 当前配置已开启，需填写 FEISHU_WEBHOOK。仅开启签名校验时需要 FEISHU_SIGNING_SECRET |
| `output.feishu.push` | 默认 meaningful 仅通知实质变化，each_run 每轮推送，on_change 仅对内容完全相同的连续成功推送去重 |

## 研究和通知

每次分析保存原始 market.csv，snapshots/ 保留最近 288 轮（含本轮，以上海时间命名）。batch_history 每次支持 1 至 20 个合约，按合约返回原始 CSV 或错误，空结果为 rows=[]。不预筛指标，GPT 可自主计算。history 和批量请求记录参数、条数或错误类型。

定时分析重新扫描全市场，关注事件另行核验，合并触发时两项都执行。每轮报告均保存。meaningful 模式要求 should_notify 为真，按 plan_id 比较最近成功推送的 revision 和 status，忽略普通报价及措辞变化。无计划的重要风险提示按文本去重。实质调整时递增版本，新计划使用新编号。list_plans 从报告读取每个计划的最新状态，include_closed=true 可查看已结束计划。旧版无编号建议仍可通过 past_advice 查询。状态、模拟成交和盈亏由 GPT 根据证据记录，系统不自动撮合。

## 关注条件

GPT 可以用 set_watch 设定稳定 ID、触发类型、原因和过期时间。list_watches 查看，manage_watch 暂停、恢复和删除。满足条件只唤醒分析，不下单。

- market_update 每秒检查一次最新行情快照，价格、成交量、持仓量及买卖一价支持 gt、lt、ge、le 比较。可能漏掉两次采样之间的瞬时变化。
- bar_close 使用 symbol、seconds、op 和 threshold，在下一根 K 线出现时比较上一根收盘价。交易时段默认最多每 5 秒检查一次。休市前最后一根可能延迟确认，断线期间可能漏掉信号，需用历史数据复核。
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

## 模拟账本与独立复盘

网页的「复盘」页显示全账本毛盈亏、净盈亏、累计 R、最近 50 笔模拟交易和最近 5 份研究报告。展开一笔交易可查看原判断、平仓理由、报告时间差与逐笔核对结果。复盘不发送飞书消息。通过 MCP 的 trade_ledger 可以按 plan_id 查询交易。

- 每个计划记录一个实际成交合约，组合分腿使用不同编号。入场时固定方向、手数、成交价、初始止损、合约乘数和判断依据。退出时按全仓一次平仓计算。当前不支持同一编号加减仓或多次平仓。未成交计划不进账本。模拟成交及依据由 GPT 填写，报告和账本在同一数据库事务内保存。旧版自由文本报告不会自动猜测成交。
- 毛盈亏按方向价差乘合约乘数和手数计算。1R 为入场价与原始止损距离对应的金额。胜负和连亏按每笔毛盈亏判断。滑点按两端参考价与成交价估算，已体现在成交价中。手续费是整笔交易的总费用，未知时净盈亏留空。累计 R 是各笔毛盈亏 R 的和，不代表账户收益率。
- 复盘前尝试核对研究目录中留存的 Tick CSV。仅核对单手、序号连续、时间及盘口端点均匹配的记录。多头平仓取买一，空头取卖一。最佳和最差 R 为持有期内这些报价相对于入场价的变化。报告后报价取入场报告生成时或之后第一笔入场侧报价，不能代替飞书送达或真实成交。未核对的数据仅为模拟报告值。
- review.enabled 控制独立任务。默认每 30 秒检查已平仓记录，连亏首次达到 review.loss_streak 时额外复盘。上海时间夜盘 02:30、上午 11:30、下午 15:00 汇总对应时段的平仓记录。交易日按退出报告里的天勤交易日归属，日复盘在该日 15:00 后进行，周复盘在当周周五 15:00 后进行。仅处理有平仓的分组，同时到期合并请求。断线或重启后补做，失败 5 分钟后重试。默认 high 推理，独立时限 1200 秒，额外消耗 Codex 额度。
- 同一 SQLite 库的 trades、reviews 和 meta 保存账本、复盘结果和已完成分组。研究目录的 experiments/ledger.json 是本轮复盘输入，reviews/ 下按 trade、loss、session、daily、weekly 存档，memory/ 按时间保留结构化研究记忆。每次盘中分析自动带入模拟统计和最近三份研究摘要。复盘任务使用单独的会话和 MCP 令牌，禁用监控修改和后台启动工具。与盘中分析一样，本机命令具有当前用户权限，研究目录不是系统隔离边界。
