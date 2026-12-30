# 丰元智能量化投资研究平台（丰元量化 · FengYuan Quant）

本地美股量化研究工作台。当前版本支持历史数据采集、模型训练、滚动样本外比较、成交模拟和账本复核。系统没有券商连接、实盘下单路径或自动晋升功能。

## V3.1 动态股票池 GPU 稳定性研究

[工程增补报告](docs/AlphaForge-Quant-GPU-Stability-V3.1.docx) · [原始指标](docs/ai-training-stability-v3.1.json)

该实验使用本机已有的 90aebdc6efb550d21a4a 研究归档，覆盖当日可用的历史成分。三个固定种子等权合并，所有种子的结果都保留。实验不操作模型注册表或订单，不占用前瞻名额。回放时遇到不能核定的持仓公司行动，账本停在最后可核验日。

已部署 GPU 容器且研究卷中有对应的 `history` 和 `raw/history` 文件时，在项目根目录分三步运行。每次新实验使用空的输出路径。已有目录不会被覆盖。默认工作目录下的已验证结果可在模型页查看。

```powershell
docker compose -f compose.yaml -f compose.gpu.yaml exec -T worker python -m afq.stability register /var/lib/afq /var/lib/afq/stability
docker compose -f compose.yaml -f compose.gpu.yaml exec -T worker python -m afq.stability train /var/lib/afq /var/lib/afq/stability
docker compose -f compose.yaml -f compose.gpu.yaml exec -T worker python -m afq.stability verify /var/lib/afq /var/lib/afq/stability
```

保持三步运行期间的代码和依赖相同，避开其他 GPU 作业。也可将已核验的目录与同级的 `<目录名>.verified.json` 一并只读挂载，设置 API 容器的 `AFQ_STABILITY_DIR` 指向该目录。通过 `GET /api/v1/research/stability` 读取研究汇总，通过 `GET /api/v1/research/stability/predictions?day=2026-06-26` 复核指定日期的逐股结果。

## V3.0 训练中心与 GPU 回放

在支持 NVIDIA GPU 的 Docker Desktop 环境中运行 `.\deploy.cmd -Gpu`。训练容器使用 PyTorch 2.11.0+cu130 和自动混合精度，API、数据库迁移、树模型与独立推理保留 CPU 路径。可先运行 `.\deploy.cmd -Gpu -ConfigOnly` 校验配置。每折报告的 `resources.device` 记录实际设备，显存不足时记录回退原因。

本机已有 CUDA 版 PyTorch 和已迁移的 SQLite 研究库时，可用 `python scripts/train-gpu-replay.py 58b2f29606e84545b5ca .dev/my-gpu-replay` 在全新目录复跑。脚本禁止使用已保护的影子日期，并要求每折实际使用 CUDA。历史回放不计入正式前瞻。

将 `AFQ_DATA_DIR` 指向回放目录后，`python -m afq.recheck <运行编号>` 执行原环境完整复核。附加 `--transfer` 只检查跨平台预测、诊断和交易账本，不能用于审批。查看[执行报告](docs/AlphaForge-Quant-V3-GPU.docx)和[两种环境的实验记录](docs/ai-training-v3-evidence.json)。

## V1.2 验收入口

[验收与限制](docs/v1.2-acceptance.md) · [退化诊断](docs/v1.2-model-diagnosis.md) · [动态股票池](docs/v1.2-data-governance.md) · [自主训练](docs/v1.2-model-evolution.md) · [盈利验证](docs/v1.2-profitability.md) · [模拟闭环](docs/v1.2-paper-trading.md) · [工作台](docs/v1.2-ui.md) · [部署与恢复](docs/v1.2-deployment.md)

本轮两个固定池和六档动态池均未通过验证。已查看的回测和历史模拟只作研究。默认保持观察，不允许新增模拟风险。独立 Docker 验收使用 `.\deploy.cmd -Isolated`，通过容器内部回环检查，不占用宿主机端口。与日常运行使用不同的项目、卷及镜像标签。

## V1.1 验收入口

[执行计划](docs/v1.1-execution.md) · [开发与验证结果](docs/v1.1-verification.md) · [多市场基线](docs/multi-market-plan-v1.1.md)

工作台新增跨市场日线分区、逐日成分统计、试验登记、同成本对照和独立影子终检。训练与交易目前限于美股日线。沪深分区只用于完整性、时点和版本核验。历史模拟通过也不能自动开通交易。

## 自动运行

已支持登记日线、后台自动训练、按交易日预测、月末形成目标、下一交易日模拟撮合及到期核验。打开“自动交易计划”查看训练、行情时点、观察状态、风控和模拟委托。未通过验证的模型保留预测，禁止新增交易。夜间归档补录只能用于研究。

- [自动计划、数据格式、保护措施与接口](docs/automation.md)
- [二十个公开系统的设计资料与适用边界](docs/system-research.md)
- [功能审查、验证证据及待办项](docs/functional-review.md)

## 在 Windows 打开

双击根目录的 [deploy.cmd](deploy.cmd)。脚本连接 Docker Desktop 的 Linux 引擎，构建镜像，执行数据库迁移，核验发布文件后打开 [量化研究总览](http://127.0.0.1:8888/)。网页和 API 共用唯一入口。训练进程、PostgreSQL 均留在容器网络。宿主机无需启动 Python 服务。

登录后先选择业务中心。通过侧栏「展开全部」访问五个中心与运行总览，共 31 个页面。按 Ctrl+K 检索证券。可在「市场与证券」查询历史日线，在「行情与事件」核对分市场样本，在「数据快照」核对来源和训练限制。训练参数位于「控制面板」的模型训练栏。参见[页面清单](docs/ui/PAGE_INVENTORY.md)及[本机数据审查](docs/项目与数据审查.md)。

- 本机配置 `AFQ_DEV_MODE=1` 允许本机用户无需登录查看、提交和取消研究任务。请勿将开发服务转发到外部网络。
- 需要鉴权时使用 `AFQ_DEV_MODE=0` 与独立的 `AFQ_TOKEN`。令牌只保存在服务环境与当次网页内存。保管好 `.env`，其中还记录数据库凭据和持久卷配置。
- 启用发布监听后，源码、测试、Docker 构建输入及 Compose 配置变化稳定后自动重建。运行 `.\scripts\watch.ps1 -Status` 可核对当前状态。训练任务尚未结束时延后替换。构建失败保留正在使用的容器，错误写入 `.dev/release-build.log.err`。文档、构建输出、研究数据与日志的变化不触发构建。

## 数据和复现

以下命令在 PowerShell 中执行。第一行指定本项目解释器。`history` 默认取纽约前一自然日之前含该日的 50 年区间，实际交易日取自 XNYS。首次采集需联网，完整缓存支持 `--offline`。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m afq history --as-of 2026-12-24 --offline
& $py scripts/audit-history.py
& $py -m afq collect --archive --offline
& $py -m afq research --archive --offline --epochs 5
& $py -m afq verify --run 27edee3b1ad248898c1edea6b72cd738
& $py -m afq.recheck 27edee3b1ad248898c1edea6b72cd738
& $py -m afq status
```

首次下载或更新时指定新的截止日并去掉 `--offline`。服务器每日发布的文件可能变化，原始文件按请求日期缓存，同一日期不会覆盖旧缓存。相同数据清单可离线复算。`history` 成功后会更新本机 `history/latest.json`。已完成的运行继续引用旧快照。使用 `--local` 可导入自备的合规 CSV 或 Parquet，不能与 `--archive` 同用。不选归档子集且不指定文件时，使用固定版本的 LEAN 小样本。

完整行情、模型和生成的研究记录保存在本机。Compose 使用研究卷，宿主机的 `afq-data` 可能是另一套工作区。历史登记从研究卷的 `history/latest.json` 读取。上面的固定日期仅供复现实例使用，实际可用日期以对应缓存为准。归档可浏览不代表已经取得训练或回测授权。使用[只读核验脚本](scripts/audit-workspace-data.py)复查当前服务的数据量、来源和准入限制。

## 研究结果与后续行情

- 版本 1.1 的实验登记证券顺序、快照、方向基线、佣金、滑点及风控预算。每个模型的全部测试日都会在新进程中复算，主模型与增量候选各自保存预测。实验详情见 [整改与验收记录](docs/remediation.md)。
- 对手动运行，可在“历史模拟”初始化跨日账户，再从“数据快照”选择同源、同证券、旧记录完全一致且延长日期的快照，点击“同步所选快照”。日终追加到期结果，不改写原报告。历史补录和前瞻观察分别记账。前瞻模型默认只观察。
- 同日重新拉取指定文件使用 `history --as-of 2026-12-24 --refresh prices.parquet`。如需同步多份源文件，可重复 `--refresh`。原始数据和历史版本保留。使用 `history --as-of 2026-12-24 --offline --universe AAPL AIG BAC WM DECK` 可登记不同候选池，SPY 自动添加。调仓只选择当日有效成分，训练仍要求候选证券完整连续，不能把结果推广到全市场。

## Docker 发布与检查

所有发布固定到 `127.0.0.1:8888`。在 Windows 项目根目录使用下列命令。`-Watch` 持续监听后续修改，重复运行只保留一个监听进程。`-Verify` 执行镜像测试和只读 HTTP 验收，复用同一发布。

```powershell
.\scripts\start.ps1 -Watch
.\scripts\watch.ps1 -Status
.\scripts\verify-docker.ps1
docker compose ps -a
docker compose logs --tail 100 worker api
```

停止自动发布可执行 `.\scripts\watch.ps1 -Stop`，不会停止在线服务。要停止服务再执行 `docker compose stop`。Linux 单次部署使用 `bash scripts/start.sh`。`-Offline` 或 `--offline` 只启动现有镜像，修改后应进行正常构建。请勿删除持久数据卷。

### 已有工作区的迁移

本机历史 SQLite 目录保留为迁移前副本。下节的 SQLite 工具只处理历史副本。网页使用 Docker 的 PostgreSQL 与研究卷。两者须成对备份，并单独保管 `.env`。切换后在旧目录运行离线研究不会更新在线数据。下文的数据复现命令用于本地离线环境，容器内命令可用 `docker compose exec -T worker python -m afq status`。

仅在迁移到**空的**持久卷时可使用 `scripts/import-workspace.py`。先停止写入、核验备份、初始化新卷和表结构，再将已校验的备份目录只读挂载到 `/backup`，脚本只读挂载到 `/app/import-workspace.py`，用 `migrate` 容器执行。迁移完整保留历史参数与签章，拒绝覆盖已有数据。

## 备份和隔离恢复

等待队列空闲，在项目目录执行。备份脚本使用 SQLite 在线备份接口、研究产物清单和 SHA-256 校验，恢复只新建独立目录。备份不包含密钥和 Python 运行环境。适用范围为本机 SQLite 版。

```powershell
& $py scripts/storage.py backup
$copy = Get-ChildItem .dev\backups -Directory | Sort-Object Name -Descending | Select-Object -First 1
& $py scripts/storage.py verify $copy.FullName
& $py scripts/storage.py restore $copy.FullName
```

隔离恢复在 `.dev/restores` 生成副本。核对输出中的资金、报告和归档后再决定是否切换。脚本不会覆盖运行目录。Docker 数据库与卷需另行备份，尚未演练容器恢复。

更多信息见 [接口与数据字典](docs/contracts.md) 和 [模型卡与决策](docs/decisions.md)。
