# AlphaForge Quant

本地美股量化研究工作台。当前版本支持历史数据采集、模型训练、滚动样本外比较、成交模拟和账本复核。系统没有券商连接、实盘下单路径或自动晋升功能。

## V1.1 验收入口

[执行计划](docs/v1.1-execution.md) · [开发与验证结果](docs/v1.1-verification.md) · [多市场基线](docs/multi-market-plan-v1.1.md)

工作台新增跨市场日线分区、逐日成分统计、试验登记、同成本对照和独立影子终检。训练与交易目前限于美股日线。沪深分区只用于完整性、时点和版本核验。历史模拟通过也不能自动开通交易。

## 自动运行

已支持登记日线、后台自动训练、按交易日预测、月末形成目标、下一交易日模拟撮合及到期核验。展开“计划与信号”查看训练、行情时点、观察状态、风控和模拟委托。未通过验证的模型保留预测，禁止新增交易。夜间归档补录只能用于研究。

- [自动计划、数据格式、保护措施与接口](docs/automation.md)
- [二十个公开系统的设计资料与适用边界](docs/system-research.md)
- [功能审查、验证证据及待办项](docs/functional-review.md)

## 在 Windows 打开

从项目根目录执行下面的命令。已有进程健康时可重复执行。

```powershell
.\scripts\start-local.ps1
```

访问 [本机工作台](http://127.0.0.1:8888)。开发环境直接进入策略验证页面。默认启用“归档子集”，选择训练轮数后点“启动实验”。训练完成后页面显示新运行，在右侧下拉框可以选择旧运行。在“历史模拟”的成交表点击“追溯”，核对标的、预测时点、预期收益、实际表现和风控依据。刷新页面无需输入密钥。

- `AFQ_DEV_MODE=1` 表示本地免登录，任意本机用户都可查看、提交和取消研究任务。仅绑定回环地址，无跨域授权。不要通过公网、端口转发或反向代理暴露开发服务。
- 需要鉴权的配置使用 `AFQ_DEV_MODE=0` 与独立的 `AFQ_TOKEN`，修改后重启 API。令牌只保存在服务环境与当次网页内存。不要提交或发送 `.env`。
- 本机运行使用 SQLite、`afq-data` 和 `.dev`。从新检出目录开始，需要 Python 3.12–3.14、Node.js 22.12 以上、Rust 1.90 和 MSVC 生成工具。先运行 `.\scripts\verify-local.ps1 -TestOnly`，再执行启动脚本。
- 本机日志在 `.dev/afq-api.err.log`、`.dev/afq-worker.out.log` 和 `.dev/afq-worker.err.log`。启动脚本记录本机进程编号。重新编译 Rust 前应先等后台任务完成并停止本项目进程，避免 Windows 锁定 DLL。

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

完整行情、模型和生成的研究记录保存在本机，不进入 Git 或 Docker 构建上下文。关键产物包括 [50 年覆盖报告](afq-data/audits/90aebdc6efb550d21a4a/coverage.md)、[校验清单](afq-data/history/90aebdc6efb550d21a4a/manifest.json)、[实验报告](afq-data/runs/27edee3b1ad248898c1edea6b72cd738/report.md) 与 [测试记录](docs/progress.md)。

## 研究结果与后续行情

- 版本 1.1 的实验登记证券顺序、快照、方向基线、佣金、滑点及风控预算。每个模型的全部测试日都会在新进程中复算，主模型与增量候选各自保存预测。实验详情见 [整改与验收记录](docs/remediation.md)。
- 对手动运行，可在“历史模拟”初始化跨日账户，再从“数据与快照”选择同源、同证券、旧记录完全一致且延长日期的快照，点击“同步所选快照”。日终追加到期结果，不改写原报告。历史补录和前瞻观察分别记账。前瞻模型默认只观察。
- 同日重新拉取指定文件使用 `history --as-of 2026-12-24 --refresh prices.parquet`。如需同步多份源文件，可重复 `--refresh`。原始数据和历史版本保留。使用 `history --as-of 2026-12-24 --offline --universe AAPL AIG BAC WM DECK` 可登记不同候选池，SPY 自动添加。调仓只选择当日有效成分，训练仍要求候选证券完整连续，不能把结果推广到全市场。

## Docker 入口

保留已运行的 8888 原生服务时，从具备 Docker 访问权限的 Windows 账户执行以下命令。验证使用独立项目、镜像标签与持久数据卷，默认由 Docker 分配回环端口，脚本末尾输出实际地址。

```powershell
.\scripts\verify-docker.ps1
docker compose -p alphaforge-quant-verify stop
```

仅测试引擎连接使用 `-EngineOnly`。配置解析、镜像构建和容器内测试是独立的验证步骤。真实容器验收需要收到容器内的 HTTP 模拟成交确认和 Ready 输出。


先确认 Docker Desktop 的 Linux 容器引擎已运行。本机原生版使用 8888，Compose 另用 8889，均绑定回环地址。可以通过 `AFQ_DOCKER_PORT` 指定容器映射端口。若单独运行容器并使用 8888，请先确认该端口空闲。初次启动生成缺失的本地配置，保留已存在的配置。指定验证参数会在容器内运行单元测试与一次包含真实训练的 HTTP 测试。

```powershell
.\scripts\start.ps1 -ConfigOnly
.\scripts\start.ps1 -Verify
docker compose ps -a
docker compose logs --tail 100 worker api
docker compose stop
```

Linux 使用 `bash scripts/start.sh --verify`。镜像、本地行情均已缓存时可分别使用 `-Offline` 或 `--offline`。离线启动只检查服务、页面、任务环境和存储。Docker 使用独立的 PostgreSQL 和研究卷，本机已有研究结果不会自动迁入容器。容器启动后可在 worker 执行 `docker compose exec -T worker python -m afq history --as-of 2026-12-24`。数据库无对外映射，前端由 API 同源提供。部署验证状态见 [执行记录](docs/progress.md)。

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
