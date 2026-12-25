# 数据字典与接口

## 日线输入

可在“数据与快照”上传 UTF-8 CSV，或用 CLI 导入 CSV 和 Parquet。网页单批上限 16 MB、25 万行，要求登记来源并确认拥有本地研究授权。列名固定，顺序不限，交易日按纽约日期计算，币种为美元。

```text
date,symbol,open,high,low,close,volume,split,dividend
```

- `date` 按 YYYY-MM-DD 表示交易日，与大写 `symbol` 组成日线键。多版本行需提供带时区且互异的可见时点。单机模型最少三只股票和 SPY，最多 31 只股票和 SPY。至少 1,437 个共同交易日可进入当前训练协议。更短的有效文件可先登记快照。
- `open`、`high`、`low`、`close` 为当日可交易价格。四项均须为正，开收盘位于最低与最高之间。`volume` 为当日成交股数。工作台只接受完整会话的正成交量。
- `split` 为生效日每股变成几股，通常为 1。`dividend` 为当日每股现金股息，通常为 0。暂只允许整数正向拆股，不能把总回报复权价当作交易价再加股息。
- 日线可选带时区的 `event_at`、`published_at`、`available_at`、`ingested_at`。取各行最晚时点，在 XNYS 收盘后五分钟冻结当日可见的最新记录。若只提供迟到数据则拒绝。缺少时点时按收盘后五分钟回放。归档采集时间和历史可见假设分别记录。
- 可选 `revision`、布尔型 `member`、`pay_date`。除息日先确认为应收，派息日转现金，缺派息日时保留应收，不用于购买。
- 上传失败进入 `quarantine`。通过校验后 `snapshots/<id>/manifest.json` 记录来源、文件摘要、区间、标的、行数和可见时间假设。`bars.parquet` 存一致口径日线。任务可按快照 ID 选择已有数据，启动前复核文件摘要。

长期档案另保存在 `history/<id>`。`members.parquet` 使用当时有效的成员区间，`actual_price` 排除沿用前收与停牌，`valid_bar` 检查交易价格和成交量。两个标志均为真只表示具备基础字段，仍需处理各来源的复权与公司行动口径。`universe.parquet` 保存固定研究池，`SPX.csv` 仅有指数收盘值。`audits/<id>` 中的 `missing.csv` 和 `excluded.csv` 分别列出未到记录与不可交易记录。

## 运行和资金

每个成功运行都有独立 `runs/<run_id>`。协议、环境与源码摘要保存在 `protocol.json`。特征和预测分别写入 `features.parquet` 与 `predictions.parquet`。主预测 ID 格式为“运行编号-决策日期-股票代码”，增量预测和前瞻预测分别追加 `-incremental` 和 `-forward`。`outcomes.parquet` 只写成熟结果，`ready_at` 表示最早可验证时间。追溯通过左连接保留未成熟记录，未到期收益为 null。

`models/<tag>` 保存特征顺序、均值和方差尺度、校准参数、损失轨迹、模型权重与树文件。`backtest-*.json` 和 `paper-*.json` 中的账户相互独立。订单数量为有符号整股，正数买入，负数卖出。以 `_cents` 结尾的字段和原始账本净值以美分计，报告中以 `_usd` 结尾的字段及图形序列以美元计。收益率和回撤在 API 中按小数返回。`checksums.json` 记录各产物 SHA-256 摘要。

SQLite 的 `jobs` 和 `audit` 保存任务状态、幂等键、所有者租约和变化日志。运行态心跳每 30 秒续期。租约过期后可重新认领并创建独立产物目录，旧所有者不能写回完成状态。训练时在批次或树迭代之间检查，数据库轮询间隔一秒，复核进程另有 240 秒超时，已产生的临时文件不作为完成报告。

## API

本机 [交互接口文档](http://127.0.0.1:8888/docs) 与实际运行版本一致。`/health/live` 报告进程存活，`/health/ready` 检查数据库迁移、开发访问模式及实盘关闭状态。以下路径均以 `/api/v1` 为前缀。

- `POST /imports?source=名称&declared=true` 的正文为 CSV 字节，Content-Type 为 text/csv。成功返回 201 和快照信息。`GET /snapshots`、`GET /snapshots/{id}` 与 `GET /quality-issues` 可查看快照及历史隔离记录。`GET /history` 返回长期归档概况。
- `POST /training-runs` 与 `POST /backtests` 提交同一完整实验。发送 `Idempotency-Key`，同键同参数复用原任务，同键异参为 409。`epochs` 为 1 至 50 的整数，`offline` 使用离线缓存，`archive` 选择长期归档子集，`snapshot_id` 选择冻结快照。归档和快照不可同时指定。服务拒绝任意文件路径和实盘字段。
- `GET /jobs`、`GET /jobs/{id}`、`POST /jobs/{id}/cancel` 查询或取消。列表最多返回最近 50 个任务。提交返回 202 与任务地址，完成后使用 `run_id` 查询。
- `GET /models/{rid}`、`GET /evaluations/{rid}`、`GET /evaluations/{rid}/evidence` 返回模型记录、绩效和校验后的报告正文、风控记录与账本摘要。
- `GET /paper/{rid}/ledger`、`GET /paper/orders/{oid}?rid=...`、`GET /risk/decisions?rid=...` 与 `GET /predictions/{pid}/trace` 查询模拟账本、成交、风控及单日输入。组合级拒绝可以按当日任一标的检查相关输入。

开发环境免登录，保留本机同源限制。关闭开发模式后，业务 API 需要本地 Bearer 令牌。开发模式禁止独立验证、回退与解冻。在鉴权模式，`AFQ_TOKEN` 对应研究员，另可配置独立的 `AFQ_VIEWER_TOKEN`、`AFQ_VALIDATOR_TOKEN`、`AFQ_RISK_TOKEN`。长度至少 24，重复令牌拒绝访问。PostgreSQL 的迁移、API、工作进程分用不同数据库角色。


## 跨日账户与审核

- `POST /paper/{rid}/sync` 接收 `snapshot_id`。首次用本次实验的快照建立独立账户。后续快照需完全包含原有历史，不允许静默修订。账户、逐日记录、预测、到期结果和审计在同一事务中提交。重复同步当前快照只查询。重复日期、顺序异常和账本冲突拒绝处理。
- `GET /paper/{rid}/forward` 和 `GET /paper/{rid}/days?limit=50` 查询最新账户与逐日记录。历史主预测和增量预测各自独立，未到期时观测值为空。已经封存的报告以当时证据为准，后续到期数据可从追溯接口查看。
- `POST /risk/freeze` 与 `POST /risk/resume` 需要 `run_id`、账户 `version` 和 `reason`。冻结会撤销未成交意图，解冻需要风险审核，账本失配、超回撤或模型不合格时禁止解除。
- `GET /models/{rid}/state` 查看审核状态。`POST /models/{rid}/review` 接收 `version`、`reason`、`target`。可申请 validated、shadow、paper 或 rejected。只接受符合状态顺序和证据要求的更新。风险人员可用 `POST /models/{rid}/rollback` 与版本号和原因隔离模型、冻结账户并退出后续决策。尚无可自动切换的冠军指针。
- `AFQ_MAX_SECONDS` 默认 3600 秒，`AFQ_MIN_FREE_MB` 默认 512 MB。在工作进程中生效。超预算任务失败并留痕，不影响已有账户和历史实验。

## 持续运行接口

自动计划、行情接收、日线校验、模拟信号、合格影子观察和分年归因见 [自动运行说明](automation.md)。自动任务使用保留的幂等键前缀 `auto-`。计划版本、模型版本和模拟账户版本独立检查。自动账户拒绝在普通同步接口手动更换数据源。
