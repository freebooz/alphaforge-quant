# 页面清单与修改前后对照

以 research.ts 的菜单项和 App.vue 的实际分派为准。二级项包含各组首项。32 个常规页面都是原有入口。62 个带参数的访问状态共用这些页面。另计应用入口及 3 个兼容入口。各行的“前”和“后”链接均为 1920×1080 的真实截图。

页面状态包括当前可用数据、空态、受限提示。核对的是页面到达、布局和可见内容，具体点击另见[交互证据](evidence.md)。工作区共享 App、WorkspaceMenu、TerminalBar、Icon 与表格基础样式。入口组件按分派和主要子组件列出，动态组件是否挂载受数据和权限影响。

## 运行总览

统一状态栏、五中心等高卡与告警表。重点核对摘要、异常、刷新。

| 页面或标签 | 路径 | 类别 | 核心内容 | 入口及相关组件 | 表格 / 画布 | 前 | 后 | 运行 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 运行总览 | #/overview | 业务表格 | 跨中心状态与异常 | [SystemOverview.vue](../../../web/src/SystemOverview.vue)、[CenterActivity.vue](../../../web/src/CenterActivity.vue) | 1 / 0 | [1920×1080](screenshots/before/grid/overview-1920.png) | [1920×1080](screenshots/after/grid/overview-1920.png) | 已到达 |


## 数据管理

统一数据页签、过滤行、表格与横向滚动。重点核对分类、筛选、表格宽度。

| 页面或标签 | 路径 | 类别 | 核心内容 | 入口及相关组件 | 表格 / 画布 | 前 | 后 | 运行 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 数据总览 | #/data-center | 图表与工作区 | 入库、覆盖与准入 | [DataCenterOverview.vue](../../../web/src/DataCenterOverview.vue)、[DataTrend.vue](../../../web/src/DataTrend.vue) | 16 / 1 | [1920×1080](screenshots/before/data/data-center-1920.png) | [1920×1080](screenshots/after/data/data-center-1920.png) | 已到达 |
| 数据浏览器 | #/browser | 业务表格 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/browser-1920.png) | [1920×1080](screenshots/after/data/browser-1920.png) | 已到达 |
| 市场与证券 | #/market | 业务表格 | 证券、成分和历史股票池 | [Workbench.vue](../../../web/src/Workbench.vue)、[MarketInventory.vue](../../../web/src/MarketInventory.vue)、[EquityArchive.vue](../../../web/src/EquityArchive.vue)、[Quotes.vue](../../../web/src/Quotes.vue) | 1 / 0 | [1920×1080](screenshots/before/data/market-1920.png) | [1920×1080](screenshots/after/data/market-1920.png) | 已到达 |
| 行情与事件 | #/prices | 业务表格 | 量价、比较与公司事件 | [Workbench.vue](../../../web/src/Workbench.vue)、[Quotes.vue](../../../web/src/Quotes.vue)、[PriceChart.vue](../../../web/src/PriceChart.vue)、[ReviewSeries.vue](../../../web/src/ReviewSeries.vue) | 1 / 0 | [1920×1080](screenshots/before/data/prices-1920.png) | [1920×1080](screenshots/after/data/prices-1920.png) | 已到达 |
| 数据源与采集 | #/sources | 业务表格 | 采集、补采和额度 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue) | 2 / 0 | [1920×1080](screenshots/before/data/sources-1920.png) | [1920×1080](screenshots/after/data/sources-1920.png) | 已到达 |
| 数据质量与治理 | #/quality | 业务表格 | 完整性、差异与修复 | [Workbench.vue](../../../web/src/Workbench.vue)、[CenterGovernance.vue](../../../web/src/CenterGovernance.vue) | 5 / 0 | [1920×1080](screenshots/before/data/quality-1920.png) | [1920×1080](screenshots/after/data/quality-1920.png) | 已到达 |
| 数据快照与版本 | #/snapshots | 业务表格 | 版本、血缘与历史时点 | [Workbench.vue](../../../web/src/Workbench.vue) | 1 / 0 | [1920×1080](screenshots/before/data/snapshots-1920.png) | [1920×1080](screenshots/after/data/snapshots-1920.png) | 已到达 |
| 数据浏览器 · 全部数据集 | #/browser?tab=all | 子视图 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/browser-tab-all-1920.png) | [1920×1080](screenshots/after/data/browser-tab-all-1920.png) | 已到达 |
| 数据浏览器 · 行情数据 | #/browser?tab=quotes | 子视图 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/browser-tab-quotes-1920.png) | [1920×1080](screenshots/after/data/browser-tab-quotes-1920.png) | 已到达 |
| 数据浏览器 · 财务数据 | #/browser?tab=finance | 子视图 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/browser-tab-finance-1920.png) | [1920×1080](screenshots/after/data/browser-tab-finance-1920.png) | 已到达 |
| 数据浏览器 · 宏观经济数据 | #/browser?tab=macro | 子视图 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/browser-tab-macro-1920.png) | [1920×1080](screenshots/after/data/browser-tab-macro-1920.png) | 已到达 |
| 数据浏览器 · 指数与成分数据 | #/browser?tab=index | 子视图 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/browser-tab-index-1920.png) | [1920×1080](screenshots/after/data/browser-tab-index-1920.png) | 已到达 |
| 数据浏览器 · 公司行动 | #/browser?tab=actions | 子视图 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/browser-tab-actions-1920.png) | [1920×1080](screenshots/after/data/browser-tab-actions-1920.png) | 已到达 |
| 数据浏览器 · 最近浏览 | #/browser?tab=recent | 子视图 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 0 / 0 | [1920×1080](screenshots/before/data/browser-tab-recent-1920.png) | [1920×1080](screenshots/after/data/browser-tab-recent-1920.png) | 已到达 |
| 数据浏览器 · 我的收藏 | #/browser?tab=stars | 子视图 | 目录与数据样本 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 0 / 0 | [1920×1080](screenshots/before/data/browser-tab-stars-1920.png) | [1920×1080](screenshots/after/data/browser-tab-stars-1920.png) | 已到达 |
| 市场与证券 · 证券全景列表 | #/market?tab=all | 子视图 | 证券、成分和历史股票池 | [Workbench.vue](../../../web/src/Workbench.vue)、[MarketInventory.vue](../../../web/src/MarketInventory.vue)、[EquityArchive.vue](../../../web/src/EquityArchive.vue)、[Quotes.vue](../../../web/src/Quotes.vue) | 1 / 0 | [1920×1080](screenshots/before/data/market-tab-all-1920.png) | [1920×1080](screenshots/after/data/market-tab-all-1920.png) | 已到达 |
| 市场与证券 · 美股 | #/market?tab=us | 子视图 | 证券、成分和历史股票池 | [Workbench.vue](../../../web/src/Workbench.vue)、[MarketInventory.vue](../../../web/src/MarketInventory.vue)、[EquityArchive.vue](../../../web/src/EquityArchive.vue) | 1 / 0 | [1920×1080](screenshots/before/data/market-tab-us-1920.png) | [1920×1080](screenshots/after/data/market-tab-us-1920.png) | 已到达 |
| 市场与证券 · A 股 | #/market?tab=cn | 子视图 | 证券、成分和历史股票池 | [Workbench.vue](../../../web/src/Workbench.vue)、[MarketData.vue](../../../web/src/MarketData.vue)、[ReviewSeries.vue](../../../web/src/ReviewSeries.vue) | 0 / 0 | [1920×1080](screenshots/before/data/market-tab-cn-1920.png) | [1920×1080](screenshots/after/data/market-tab-cn-1920.png) | 已到达 |
| 市场与证券 · ETF | #/market?tab=etf | 子视图 | 证券、成分和历史股票池 | [Workbench.vue](../../../web/src/Workbench.vue)、[MarketInventory.vue](../../../web/src/MarketInventory.vue) | 1 / 0 | [1920×1080](screenshots/before/data/market-tab-etf-1920.png) | [1920×1080](screenshots/after/data/market-tab-etf-1920.png) | 已到达 |
| 市场与证券 · 指数 | #/market?tab=index | 子视图 | 证券、成分和历史股票池 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/market-tab-index-1920.png) | [1920×1080](screenshots/after/data/market-tab-index-1920.png) | 已到达 |
| 市场与证券 · 退市证券 | #/market?tab=delisted | 子视图 | 证券、成分和历史股票池 | [Workbench.vue](../../../web/src/Workbench.vue)、[EquityArchive.vue](../../../web/src/EquityArchive.vue) | 0 / 0 | [1920×1080](screenshots/before/data/market-tab-delisted-1920.png) | [1920×1080](screenshots/after/data/market-tab-delisted-1920.png) | 已到达 |
| 市场与证券 · 历史股票池 | #/market?tab=pool | 子视图 | 证券、成分和历史股票池 | [Workbench.vue](../../../web/src/Workbench.vue)、[MarketInventory.vue](../../../web/src/MarketInventory.vue)、[DynamicPools.vue](../../../web/src/DynamicPools.vue) | 2 / 0 | [1920×1080](screenshots/before/data/market-tab-pool-1920.png) | [1920×1080](screenshots/after/data/market-tab-pool-1920.png) | 已到达 |
| 行情与事件 · 实时行情 | #/prices?tab=live | 子视图 | 量价、比较与公司事件 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 0 / 0 | [1920×1080](screenshots/before/data/prices-tab-live-1920.png) | [1920×1080](screenshots/after/data/prices-tab-live-1920.png) | 已到达 |
| 行情与事件 · 历史行情 | #/prices?tab=history | 子视图 | 量价、比较与公司事件 | [Workbench.vue](../../../web/src/Workbench.vue)、[Quotes.vue](../../../web/src/Quotes.vue)、[ReviewSeries.vue](../../../web/src/ReviewSeries.vue) | 1 / 0 | [1920×1080](screenshots/before/data/prices-tab-history-1920.png) | [1920×1080](screenshots/after/data/prices-tab-history-1920.png) | 已到达 |
| 行情与事件 · K 线分析 | #/prices?tab=chart | 子视图 | 量价、比较与公司事件 | [Workbench.vue](../../../web/src/Workbench.vue)、[Quotes.vue](../../../web/src/Quotes.vue)、[PriceChart.vue](../../../web/src/PriceChart.vue) | 1 / 1 | [1920×1080](screenshots/before/data/prices-tab-chart-1920.png) | [1920×1080](screenshots/after/data/prices-tab-chart-1920.png) | 已到达 |
| 行情与事件 · 多证券对比 | #/prices?tab=compare | 子视图 | 量价、比较与公司事件 | [Workbench.vue](../../../web/src/Workbench.vue)、[Quotes.vue](../../../web/src/Quotes.vue) | 2 / 1 | [1920×1080](screenshots/before/data/prices-tab-compare-1920.png) | [1920×1080](screenshots/after/data/prices-tab-compare-1920.png) | 已到达 |
| 行情与事件 · 分红与拆股 | #/prices?tab=actions | 子视图 | 量价、比较与公司事件 | [Workbench.vue](../../../web/src/Workbench.vue)、[Quotes.vue](../../../web/src/Quotes.vue) | 1 / 0 | [1920×1080](screenshots/before/data/prices-tab-actions-1920.png) | [1920×1080](screenshots/after/data/prices-tab-actions-1920.png) | 已到达 |
| 行情与事件 · 停复牌与公司事件 | #/prices?tab=events | 子视图 | 量价、比较与公司事件 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/prices-tab-events-1920.png) | [1920×1080](screenshots/after/data/prices-tab-events-1920.png) | 已到达 |
| 数据源与采集 · 数据源管理 | #/sources?tab=providers | 子视图 | 采集、补采和额度 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue) | 2 / 0 | [1920×1080](screenshots/before/data/sources-tab-providers-1920.png) | [1920×1080](screenshots/after/data/sources-tab-providers-1920.png) | 已到达 |
| 数据源与采集 · 采集任务 | #/sources?tab=tasks | 子视图 | 采集、补采和额度 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 1 / 0 | [1920×1080](screenshots/before/data/sources-tab-tasks-1920.png) | [1920×1080](screenshots/after/data/sources-tab-tasks-1920.png) | 已到达 |
| 数据源与采集 · 实时入库记录 | #/sources?tab=parts | 子视图 | 采集、补采和额度 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/sources-tab-parts-1920.png) | [1920×1080](screenshots/after/data/sources-tab-parts-1920.png) | 已到达 |
| 数据源与采集 · 历史数据补采 | #/sources?tab=backfill | 子视图 | 采集、补采和额度 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 1 / 0 | [1920×1080](screenshots/before/data/sources-tab-backfill-1920.png) | [1920×1080](screenshots/after/data/sources-tab-backfill-1920.png) | 已到达 |
| 数据源与采集 · 额度与授权 | #/sources?tab=quota | 子视图 | 采集、补采和额度 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue) | 2 / 0 | [1920×1080](screenshots/before/data/sources-tab-quota-1920.png) | [1920×1080](screenshots/after/data/sources-tab-quota-1920.png) | 已到达 |
| 数据质量与治理 · 质量评分 | #/quality?tab=score | 子视图 | 完整性、差异与修复 | [Workbench.vue](../../../web/src/Workbench.vue)、[CenterGovernance.vue](../../../web/src/CenterGovernance.vue) | 5 / 0 | [1920×1080](screenshots/before/data/quality-tab-score-1920.png) | [1920×1080](screenshots/after/data/quality-tab-score-1920.png) | 已到达 |
| 数据质量与治理 · 完整性检查 | #/quality?tab=checks | 子视图 | 完整性、差异与修复 | [Workbench.vue](../../../web/src/Workbench.vue)、[MarketData.vue](../../../web/src/MarketData.vue) | 1 / 0 | [1920×1080](screenshots/before/data/quality-tab-checks-1920.png) | [1920×1080](screenshots/after/data/quality-tab-checks-1920.png) | 已到达 |
| 数据质量与治理 · 缺失数据 | #/quality?tab=gaps | 子视图 | 完整性、差异与修复 | [Workbench.vue](../../../web/src/Workbench.vue)、[MarketInventory.vue](../../../web/src/MarketInventory.vue) | 1 / 0 | [1920×1080](screenshots/before/data/quality-tab-gaps-1920.png) | [1920×1080](screenshots/after/data/quality-tab-gaps-1920.png) | 已到达 |
| 数据质量与治理 · 异常数据 | #/quality?tab=issues | 子视图 | 完整性、差异与修复 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 3 / 0 | [1920×1080](screenshots/before/data/quality-tab-issues-1920.png) | [1920×1080](screenshots/after/data/quality-tab-issues-1920.png) | 已到达 |
| 数据质量与治理 · 跨来源差异 | #/quality?tab=diff | 子视图 | 完整性、差异与修复 | [Workbench.vue](../../../web/src/Workbench.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue) | 1 / 0 | [1920×1080](screenshots/before/data/quality-tab-diff-1920.png) | [1920×1080](screenshots/after/data/quality-tab-diff-1920.png) | 已到达 |
| 数据质量与治理 · 修复记录 | #/quality?tab=repair | 子视图 | 完整性、差异与修复 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 2 / 0 | [1920×1080](screenshots/before/data/quality-tab-repair-1920.png) | [1920×1080](screenshots/after/data/quality-tab-repair-1920.png) | 已到达 |
| 数据质量与治理 · 业务准入 | #/quality?tab=uses | 子视图 | 完整性、差异与修复 | [Workbench.vue](../../../web/src/Workbench.vue)、[CenterGovernance.vue](../../../web/src/CenterGovernance.vue) | 5 / 0 | [1920×1080](screenshots/before/data/quality-tab-uses-1920.png) | [1920×1080](screenshots/after/data/quality-tab-uses-1920.png) | 已到达 |
| 数据快照与版本 · 数据快照 | #/snapshots?tab=list | 子视图 | 版本、血缘与历史时点 | [Workbench.vue](../../../web/src/Workbench.vue) | 1 / 0 | [1920×1080](screenshots/before/data/snapshots-tab-list-1920.png) | [1920×1080](screenshots/after/data/snapshots-tab-list-1920.png) | 已到达 |
| 数据快照与版本 · 快照明细 | #/snapshots?tab=detail | 子视图 | 版本、血缘与历史时点 | [Workbench.vue](../../../web/src/Workbench.vue)、[SnapshotTools.vue](../../../web/src/SnapshotTools.vue) | 0 / 0 | [1920×1080](screenshots/before/data/snapshots-tab-detail-1920.png) | [1920×1080](screenshots/after/data/snapshots-tab-detail-1920.png) | 已到达 |
| 数据快照与版本 · 版本对比 | #/snapshots?tab=compare | 子视图 | 版本、血缘与历史时点 | [Workbench.vue](../../../web/src/Workbench.vue)、[SnapshotTools.vue](../../../web/src/SnapshotTools.vue) | 2 / 0 | [1920×1080](screenshots/before/data/snapshots-tab-compare-1920.png) | [1920×1080](screenshots/after/data/snapshots-tab-compare-1920.png) | 已到达 |
| 数据快照与版本 · 历史时点查询 | #/snapshots?tab=asof | 子视图 | 版本、血缘与历史时点 | [Workbench.vue](../../../web/src/Workbench.vue)、[DataBrowser.vue](../../../web/src/DataBrowser.vue)、[BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 1 / 0 | [1920×1080](screenshots/before/data/snapshots-tab-asof-1920.png) | [1920×1080](screenshots/after/data/snapshots-tab-asof-1920.png) | 已到达 |
| 数据快照与版本 · 数据血缘与影响分析 | #/snapshots?tab=lineage | 子视图 | 版本、血缘与历史时点 | [Workbench.vue](../../../web/src/Workbench.vue)、[SnapshotTools.vue](../../../web/src/SnapshotTools.vue) | 0 / 0 | [1920×1080](screenshots/before/data/snapshots-tab-lineage-1920.png) | [1920×1080](screenshots/after/data/snapshots-tab-lineage-1920.png) | 已到达 |


## 模型研发

统一指标强调、卡片对齐与模型长文本。重点核对任务、指标与记录形态。

| 页面或标签 | 路径 | 类别 | 核心内容 | 入口及相关组件 | 表格 / 画布 | 前 | 后 | 运行 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 模型研发中心 | #/model-center | 业务表格 | 实验状态、质量与回放 | [ModelCenterV5.vue](../../../web/src/ModelCenterV5.vue)、[TrainingReplay.vue](../../../web/src/TrainingReplay.vue)、[ModelTrainingLive.vue](../../../web/src/ModelTrainingLive.vue) | 2 / 0 | [1920×1080](screenshots/before/model/model-center-1920.png) | [1920×1080](screenshots/after/model/model-center-1920.png) | 已到达 |
| 因子库 | #/factors | 业务表格 | 因子研究与组合 | [FactorLab.vue](../../../web/src/FactorLab.vue)、[ModelPanel.vue](../../../web/src/ModelPanel.vue) | 1 / 0 | [1920×1080](screenshots/before/model/factors-1920.png) | [1920×1080](screenshots/after/model/factors-1920.png) | 已到达 |
| 样本与标签 | #/samples | 业务表格 | 样本准入与标签核验 | [TrainingReadiness.vue](../../../web/src/TrainingReadiness.vue)、[ModelPanel.vue](../../../web/src/ModelPanel.vue)、[ValidationPanel.vue](../../../web/src/ValidationPanel.vue) | 3 / 0 | [1920×1080](screenshots/before/model/samples-1920.png) | [1920×1080](screenshots/after/model/samples-1920.png) | 已到达 |
| 训练任务 | #/jobs | 业务表格 | 配置、队列、进度 | [TrainingSetup.vue](../../../web/src/TrainingSetup.vue)、[ModelTrainingLive.vue](../../../web/src/ModelTrainingLive.vue)、[JobsTable.vue](../../../web/src/JobsTable.vue)、[TrainingReplay.vue](../../../web/src/TrainingReplay.vue)、[ValidationPanel.vue](../../../web/src/ValidationPanel.vue) | 3 / 0 | [1920×1080](screenshots/before/model/jobs-1920.png) | [1920×1080](screenshots/after/model/jobs-1920.png) | 已到达 |
| 模型版本 | #/models | 图表与工作区 | 模型版本和训练损失 | [ModelPanel.vue](../../../web/src/ModelPanel.vue)、[TrainingReplay.vue](../../../web/src/TrainingReplay.vue)、[StabilityPanel.vue](../../../web/src/StabilityPanel.vue) | 2 / 1 | [1920×1080](screenshots/before/model/models-1920.png) | [1920×1080](screenshots/after/model/models-1920.png) | 已到达 |
| 预测与核验 | #/forecast | 业务表格 | 逐折验证与校准 | [ModelPanel.vue](../../../web/src/ModelPanel.vue)、[HorizonPanel.vue](../../../web/src/HorizonPanel.vue) | 2 / 0 | [1920×1080](screenshots/before/model/forecast-1920.png) | [1920×1080](screenshots/after/model/forecast-1920.png) | 已到达 |
| 模型研发中心 · 实验评估 | #/model-center?tab=quality | 子视图 | 实验状态、质量与回放 | [ModelCenterV5.vue](../../../web/src/ModelCenterV5.vue)、[TrainingReplay.vue](../../../web/src/TrainingReplay.vue)、[ModelTrainingLive.vue](../../../web/src/ModelTrainingLive.vue) | 1 / 0 | [1920×1080](screenshots/before/model/model-center-tab-quality-1920.png) | [1920×1080](screenshots/after/model/model-center-tab-quality-1920.png) | 已到达 |
| 训练任务 · 配置实验 | #/jobs?tab=create | 子视图 | 配置、队列、进度 | [TrainingSetup.vue](../../../web/src/TrainingSetup.vue)、[ModelTrainingLive.vue](../../../web/src/ModelTrainingLive.vue)、[JobsTable.vue](../../../web/src/JobsTable.vue)、[TrainingReplay.vue](../../../web/src/TrainingReplay.vue)、[ValidationPanel.vue](../../../web/src/ValidationPanel.vue) | 3 / 0 | [1920×1080](screenshots/before/model/jobs-tab-create-1920.png) | [1920×1080](screenshots/after/model/jobs-tab-create-1920.png) | 已到达 |


## 策略验证

统一收益配色、证据表、验证工具栏和对照图。重点核对图例、数值、版本及证据展示。

| 页面或标签 | 路径 | 类别 | 核心内容 | 入口及相关组件 | 表格 / 画布 | 前 | 后 | 运行 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 策略研究与验证中心 | #/validation-center | 图表与工作区 | 净收益、回撤、样本外证据 | [ValidationDashboard.vue](../../../web/src/ValidationDashboard.vue)、[ValidationChart.vue](../../../web/src/ValidationChart.vue)、[IndependentCenter.vue](../../../web/src/IndependentCenter.vue) | 7 / 3 | [1920×1080](screenshots/before/chart/validation-center-1920.png) | [1920×1080](screenshots/after/chart/validation-center-1920.png) | 已到达 |
| 策略研究与对比 | #/strategy | 图表与工作区 | 研究批次、规则、信号 | [StrategyCenter.vue](../../../web/src/StrategyCenter.vue)、[StrategyPortfolio.vue](../../../web/src/StrategyPortfolio.vue) | 1 / 1 | [1920×1080](screenshots/before/chart/strategy-1920.png) | [1920×1080](screenshots/after/chart/strategy-1920.png) | 已到达 |
| 连续组合与进化 | #/portfolio | 工作区 | 持仓与组合进化 | [StrategyContinuous.vue](../../../web/src/StrategyContinuous.vue) | 0 / 0 | [1920×1080](screenshots/before/chart/portfolio-1920.png) | [1920×1080](screenshots/after/chart/portfolio-1920.png) | 已到达 |
| 历史回测 | #/backtest | 图表与工作区 | 批次、决策、分段回测 | [HistoricalCenter.vue](../../../web/src/HistoricalCenter.vue)、[HistoricalResult.vue](../../../web/src/HistoricalResult.vue)、[HistoricalPlot.vue](../../../web/src/HistoricalPlot.vue)、[BacktestPanel.vue](../../../web/src/BacktestPanel.vue) | 3 / 1 | [1920×1080](screenshots/before/chart/backtest-1920.png) | [1920×1080](screenshots/after/chart/backtest-1920.png) | 已到达 |
| 收益与成本验证 | #/profit | 业务表格 | 收益成本和验证任务 | [ProfitCenter.vue](../../../web/src/ProfitCenter.vue)、[ProfitChart.vue](../../../web/src/ProfitChart.vue)、[ValidationPanel.vue](../../../web/src/ValidationPanel.vue) | 4 / 0 | [1920×1080](screenshots/before/chart/profit-1920.png) | [1920×1080](screenshots/after/chart/profit-1920.png) | 已到达 |
| 影子观察 | #/shadow | 工作区 | 封存实验的影子记录 | [ValidationPanel.vue](../../../web/src/ValidationPanel.vue) | 0 / 0 | [1920×1080](screenshots/before/chart/shadow-1920.png) | [1920×1080](screenshots/after/chart/shadow-1920.png) | 已到达 |
| 策略准入与回退 | #/admission | 工作区 | 准入证据与回退条件 | [DecisionReview.vue](../../../web/src/DecisionReview.vue) | 0 / 0 | [1920×1080](screenshots/before/chart/admission-1920.png) | [1920×1080](screenshots/after/chart/admission-1920.png) | 已到达 |
| 策略研究与对比 · 生成与调度 | #/strategy?tab=runs | 子视图 | 研究批次、规则、信号 | [StrategyCenter.vue](../../../web/src/StrategyCenter.vue)、[StrategyPortfolio.vue](../../../web/src/StrategyPortfolio.vue) | 1 / 0 | [1920×1080](screenshots/before/chart/strategy-tab-runs-1920.png) | [1920×1080](screenshots/after/chart/strategy-tab-runs-1920.png) | 已到达 |
| 策略研究与对比 · 进化记录 | #/strategy?tab=evolution | 子视图 | 研究批次、规则、信号 | [StrategyCenter.vue](../../../web/src/StrategyCenter.vue)、[StrategyPortfolio.vue](../../../web/src/StrategyPortfolio.vue) | 1 / 0 | [1920×1080](screenshots/before/chart/strategy-tab-evolution-1920.png) | [1920×1080](screenshots/after/chart/strategy-tab-evolution-1920.png) | 已到达 |


## 模拟交易

统一金额列、指标卡与账户分栏。重点核对金额、风险及记录展示。

| 页面或标签 | 路径 | 类别 | 核心内容 | 入口及相关组件 | 表格 / 画布 | 前 | 后 | 运行 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 模拟交易中心 | #/trading-center | 图表与工作区 | 模拟账户概况与执行 | [SimulationCenter.vue](../../../web/src/SimulationCenter.vue)、[SimulationDashboard.vue](../../../web/src/SimulationDashboard.vue) | 2 / 1 | [1920×1080](screenshots/before/wallet/trading-center-1920.png) | [1920×1080](screenshots/after/wallet/trading-center-1920.png) | 已到达 |
| 模拟账户 | #/account | 图表与工作区 | 资金、持仓、净值 | [SimulationCenter.vue](../../../web/src/SimulationCenter.vue)、[AccountPanel.vue](../../../web/src/AccountPanel.vue) | 2 / 1 | [1920×1080](screenshots/before/wallet/account-1920.png) | [1920×1080](screenshots/after/wallet/account-1920.png) | 已到达 |
| 模拟交易计划 | #/plan | 业务表格 | 自动模拟计划 | [AutomationPanel.vue](../../../web/src/AutomationPanel.vue) | 1 / 0 | [1920×1080](screenshots/before/wallet/plan-1920.png) | [1920×1080](screenshots/after/wallet/plan-1920.png) | 已到达 |
| 信号与委托 | #/signals | 业务表格 | 信号和委托 | [SimulationCenter.vue](../../../web/src/SimulationCenter.vue)、[AccountPanel.vue](../../../web/src/AccountPanel.vue) | 1 / 0 | [1920×1080](screenshots/before/wallet/signals-1920.png) | [1920×1080](screenshots/after/wallet/signals-1920.png) | 已到达 |
| 成交与对账 | #/journal | 业务表格 | 成交、分录与追溯 | [SimulationCenter.vue](../../../web/src/SimulationCenter.vue)、[AccountPanel.vue](../../../web/src/AccountPanel.vue) | 2 / 0 | [1920×1080](screenshots/before/wallet/journal-1920.png) | [1920×1080](screenshots/after/wallet/journal-1920.png) | 已到达 |
| 风险控制 | #/risk | 业务表格 | 风险、事件与限制 | [DecisionReview.vue](../../../web/src/DecisionReview.vue)、[SimulationCenter.vue](../../../web/src/SimulationCenter.vue)、[ValidationPanel.vue](../../../web/src/ValidationPanel.vue) | 4 / 0 | [1920×1080](screenshots/before/wallet/risk-1920.png) | [1920×1080](screenshots/after/wallet/risk-1920.png) | 已到达 |


## 系统运维

统一控制栅格、状态色与紧凑工具栏。重点核对运行状态和控制入口显示。

| 页面或标签 | 路径 | 类别 | 核心内容 | 入口及相关组件 | 表格 / 画布 | 前 | 后 | 运行 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 系统运维中心 | #/system-center | 工作区 | 系统任务与运行概况 | [ModuleCenter.vue](../../../web/src/ModuleCenter.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/system-center-1920.png) | [1920×1080](screenshots/after/panel/system-center-1920.png) | 已到达 |
| 控制面板 | #/runtime | 业务表格 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-1920.png) | [1920×1080](screenshots/after/panel/runtime-1920.png) | 已到达 |
| 任务与资源 | #/resources | 业务表格 | 任务、资源及智能体 | [Operations.vue](../../../web/src/Operations.vue)、[AutonomousPanel.vue](../../../web/src/AutonomousPanel.vue) | 2 / 0 | [1920×1080](screenshots/before/panel/resources-1920.png) | [1920×1080](screenshots/after/panel/resources-1920.png) | 已到达 |
| 权限与审计 | #/audit | 业务表格 | 权限和操作历史 | [Operations.vue](../../../web/src/Operations.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/audit-1920.png) | [1920×1080](screenshots/after/panel/audit-1920.png) | 已到达 |
| 系统设置与运维 | #/settings | 工作区 | 系统配置与运维 | [Operations.vue](../../../web/src/Operations.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/settings-1920.png) | [1920×1080](screenshots/after/panel/settings-1920.png) | 已到达 |
| 控制面板 · 中心总览 | #/runtime?tab=centers | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-centers-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-centers-1920.png) | 已到达 |
| 控制面板 · 自动调度 | #/runtime?tab=schedule | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-schedule-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-schedule-1920.png) | 已到达 |
| 控制面板 · 交易控制 | #/runtime?tab=trade | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-trade-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-trade-1920.png) | 已到达 |
| 控制面板 · 账户监控 | #/runtime?tab=accounts | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[SimulationCenter.vue](../../../web/src/SimulationCenter.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-accounts-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-accounts-1920.png) | 已到达 |
| 控制面板 · 风险控制 | #/runtime?tab=risk | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-risk-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-risk-1920.png) | 已到达 |
| 控制面板 · 模拟计划 | #/runtime?tab=plan | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[AutomationPanel.vue](../../../web/src/AutomationPanel.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-plan-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-plan-1920.png) | 已到达 |
| 控制面板 · 双智能体 | #/runtime?tab=agents | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[AutonomousPanel.vue](../../../web/src/AutonomousPanel.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-agents-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-agents-1920.png) | 已到达 |
| 控制面板 · 数据采集 | #/runtime?tab=collect | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-collect-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-collect-1920.png) | 已到达 |
| 控制面板 · 因子挖掘 | #/runtime?tab=factors | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-factors-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-factors-1920.png) | 已到达 |
| 控制面板 · 模型训练 | #/runtime?tab=training | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 2 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-training-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-training-1920.png) | 已到达 |
| 控制面板 · 策略调度 | #/runtime?tab=strategy | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[StrategyCenter.vue](../../../web/src/StrategyCenter.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-strategy-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-strategy-1920.png) | 已到达 |
| 控制面板 · 组合管理 | #/runtime?tab=portfolio | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[StrategyContinuous.vue](../../../web/src/StrategyContinuous.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-portfolio-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-portfolio-1920.png) | 已到达 |
| 控制面板 · 运行依赖 | #/runtime?tab=dependencies | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-dependencies-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-dependencies-1920.png) | 已到达 |
| 控制面板 · 资源监控 | #/runtime?tab=resources | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-resources-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-resources-1920.png) | 已到达 |
| 控制面板 · 异常中心 | #/runtime?tab=faults | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-faults-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-faults-1920.png) | 已到达 |
| 控制面板 · 操作记录 | #/runtime?tab=records | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-records-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-records-1920.png) | 已到达 |
| 控制面板 · 数据采集 · 审计 | #/runtime?tab=collect&operation=audit | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 5 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-collect-operation-audit-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-collect-operation-audit-1920.png) | 已到达 |
| 控制面板 · 数据采集 · 缺口 | #/runtime?tab=collect&operation=gaps | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-collect-operation-gaps-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-collect-operation-gaps-1920.png) | 已到达 |
| 控制面板 · 数据采集 · 任务 | #/runtime?tab=collect&operation=tasks | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-collect-operation-tasks-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-collect-operation-tasks-1920.png) | 已到达 |
| 控制面板 · 数据采集 · 数据集 | #/runtime?tab=collect&operation=dataset | 子视图 | 调度、设置与控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[CollectionCenter.vue](../../../web/src/CollectionCenter.vue)、[DataStatus.vue](../../../web/src/DataStatus.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/runtime-tab-collect-operation-dataset-1920.png) | [1920×1080](screenshots/after/panel/runtime-tab-collect-operation-dataset-1920.png) | 已到达 |
| 交易控制兼容入口 | #/trade-control | 兼容跳转 | 兼容交易控制 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 0 / 0 | [1920×1080](screenshots/before/panel/trade-control-1920.png) | [1920×1080](screenshots/after/panel/trade-control-1920.png) | 已到达 |
| 自动调度兼容入口 | #/schedule | 兼容跳转 | 兼容自动调度 | [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 1 / 0 | [1920×1080](screenshots/before/panel/schedule-1920.png) | [1920×1080](screenshots/after/panel/schedule-1920.png) | 已到达 |


## 应用入口

统一入口与工作区主题、表单和焦点。重点核对本机入口和路由跳转。

| 页面或标签 | 路径 | 类别 | 核心内容 | 入口及相关组件 | 表格 / 画布 | 前 | 后 | 运行 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 应用入口 | / | 入口表单 | 工作区登录 | [Portal.vue](../../../web/src/Portal.vue) | 0 / 0 | [1920×1080](screenshots/before/portal/login-1920.png) | [1920×1080](screenshots/after/portal/login-1920.png) | 已到达 |
| 工作区选择兼容入口 | #/centers | 兼容跳转 | 兼容旧书签 | [Portal.vue](../../../web/src/Portal.vue)、[SystemOverview.vue](../../../web/src/SystemOverview.vue) | 1 / 0 | [1920×1080](screenshots/before/portal/centers-1920.png) | [1920×1080](screenshots/after/portal/centers-1920.png) | 已到达 |

## 历史能力映射

按 V4 指定的十类能力，用当前 42 个可核对的功能落点分组。附件未逐条列出历史 42 项的名称或编号，以下为按现有工程的映射，不作为旧版逐项等价的证明。

| 历史板块 | 落点数 | 当前功能与页面 |
| --- | --- | --- |
| 综合工作台 | 3 | 1 [运行总览](screenshots/after/grid/overview-1920.png)、2 [数据总览](screenshots/after/data/data-center-1920.png)、3 [系统运维中心](screenshots/after/panel/system-center-1920.png) |
| 数据中心 | 6 | 4 [数据浏览器](screenshots/after/data/browser-1920.png)、5 [市场与证券](screenshots/after/data/market-1920.png)、6 [行情与事件](screenshots/after/data/prices-1920.png)、7 [数据源与采集](screenshots/after/data/sources-1920.png)、8 [数据质量与治理](screenshots/after/data/quality-1920.png)、9 [数据快照与版本](screenshots/after/data/snapshots-1920.png) |
| 投研与因子中心 | 3 | 10 [因子库](screenshots/after/model/factors-1920.png)、11 [样本与标签](screenshots/after/model/samples-1920.png)、12 [数据质量与治理 · 业务准入](screenshots/after/data/quality-tab-uses-1920.png) |
| AI 模型中心 | 5 | 13 [模型研发中心](screenshots/after/model/model-center-1920.png)、14 [训练任务](screenshots/after/model/jobs-1920.png)、15 [模型版本](screenshots/after/model/models-1920.png)、16 [预测与核验](screenshots/after/model/forecast-1920.png)、17 [模型研发中心 · 实验评估](screenshots/after/model/model-center-tab-quality-1920.png) |
| 策略与组合中心 | 4 | 18 [策略研究与对比](screenshots/after/chart/strategy-1920.png)、19 [连续组合与进化](screenshots/after/chart/portfolio-1920.png)、20 [策略研究与对比 · 生成与调度](screenshots/after/chart/strategy-tab-runs-1920.png)、21 [策略研究与对比 · 进化记录](screenshots/after/chart/strategy-tab-evolution-1920.png) |
| 独立验证中心 | 5 | 22 [策略研究与验证中心](screenshots/after/chart/validation-center-1920.png)、23 [历史回测](screenshots/after/chart/backtest-1920.png)、24 [收益与成本验证](screenshots/after/chart/profit-1920.png)、25 [影子观察](screenshots/after/chart/shadow-1920.png)、26 [策略准入与回退](screenshots/after/chart/admission-1920.png) |
| 风险管理中心 | 3 | 27 [风险控制](screenshots/after/wallet/risk-1920.png)、28 [控制面板 · 风险控制](screenshots/after/panel/runtime-tab-risk-1920.png)、29 [控制面板 · 异常中心](screenshots/after/panel/runtime-tab-faults-1920.png) |
| 交易执行中心 | 4 | 30 [模拟交易中心](screenshots/after/wallet/trading-center-1920.png)、31 [模拟交易计划](screenshots/after/wallet/plan-1920.png)、32 [信号与委托](screenshots/after/wallet/signals-1920.png)、33 [控制面板 · 交易控制](screenshots/after/panel/runtime-tab-trade-1920.png) |
| 账务与归因中心 | 3 | 34 [模拟账户](screenshots/after/wallet/account-1920.png)、35 [成交与对账](screenshots/after/wallet/journal-1920.png)、36 [控制面板 · 账户监控](screenshots/after/panel/runtime-tab-accounts-1920.png) |
| 平台管理中心 | 6 | 37 [控制面板](screenshots/after/panel/runtime-1920.png)、38 [任务与资源](screenshots/after/panel/resources-1920.png)、39 [权限与审计](screenshots/after/panel/audit-1920.png)、40 [系统设置与运维](screenshots/after/panel/settings-1920.png)、41 [控制面板 · 双智能体](screenshots/after/panel/runtime-tab-agents-1920.png)、42 [控制面板 · 自动调度](screenshots/after/panel/runtime-tab-schedule-1920.png) |

## 参数化详情

历史实验通过 run 定位，账户通过 account 定位，策略和组合使用 study、book，快照使用 sid 或 snapshot。按业务对象类型检查，离线清单省略真实对象标识。可点击的嵌套记录和历史书签在[交互证据](evidence.md)中单列。
