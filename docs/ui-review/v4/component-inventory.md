# 组件与弹层清单

在 web/src 发现 120 个源文件，含 86 个 Vue 文件。扫描了模板、直接引用、表格、弹层、图形、交互与实时数据特征。引用只列源码直接依赖，运行时异步加载、插槽和条件渲染可能不同时出现。特征是检索线索，图形也包含 SVG 图标。

## 抽屉与对话框

共 21 个 Drawer 调用点、1 个公共原生 dialog 和 12 个确认或输入调用点。已检查 [抽屉交互和查看条件](evidence.md)。原生确认框由浏览器绘制，冻结、撤销、写入和回退等确认流程未执行。

| 文件 | 位置 | 类别 | 检查范围 |
| --- | --- | --- | --- |
| [App.vue](../../../web/src/App.vue) | [251](../../../web/src/App.vue#L251) | confirm | 仅源码，避免触发操作 |
| [AutomationPanel.vue](../../../web/src/AutomationPanel.vue) | [163](../../../web/src/AutomationPanel.vue#L163) | confirm | 仅源码，避免触发操作 |
| [AutonomousPanel.vue](../../../web/src/AutonomousPanel.vue) | [164](../../../web/src/AutonomousPanel.vue#L164) | confirm | 仅源码，避免触发操作 |
| [AutonomousPanel.vue](../../../web/src/AutonomousPanel.vue) | [165](../../../web/src/AutonomousPanel.vue#L165) | confirm | 仅源码，避免触发操作 |
| [AutonomousPanel.vue](../../../web/src/AutonomousPanel.vue) | [372](../../../web/src/AutonomousPanel.vue#L372) | Drawer | 源码与公共样式，实例按截图核对 |
| [CollectionCenter.vue](../../../web/src/CollectionCenter.vue) | [120](../../../web/src/CollectionCenter.vue#L120) | Drawer | 源码与公共样式，实例按截图核对 |
| [DataStatus.vue](../../../web/src/DataStatus.vue) | [20](../../../web/src/DataStatus.vue#L20) | confirm | 仅源码，避免触发操作 |
| [DecisionReview.vue](../../../web/src/DecisionReview.vue) | [79](../../../web/src/DecisionReview.vue#L79) | confirm | 仅源码，避免触发操作 |
| [Drawer.vue](../../../web/src/Drawer.vue) | [34](../../../web/src/Drawer.vue#L34) | dialog | 焦点、关闭和滚动 |
| [EquityHistory.vue](../../../web/src/EquityHistory.vue) | [45](../../../web/src/EquityHistory.vue#L45) | Drawer | 源码与公共样式，实例按截图核对 |
| [HistoricalCenter.vue](../../../web/src/HistoricalCenter.vue) | [315](../../../web/src/HistoricalCenter.vue#L315) | Drawer | 源码与公共样式，实例按截图核对 |
| [HistoricalResult.vue](../../../web/src/HistoricalResult.vue) | [718](../../../web/src/HistoricalResult.vue#L718) | Drawer | 源码与公共样式，实例按截图核对 |
| [HorizonPanel.vue](../../../web/src/HorizonPanel.vue) | [99](../../../web/src/HorizonPanel.vue#L99) | Drawer | 源码与公共样式，实例按截图核对 |
| [IndependentCenter.vue](../../../web/src/IndependentCenter.vue) | [98](../../../web/src/IndependentCenter.vue#L98) | Drawer | 源码与公共样式，实例按截图核对 |
| [MarketInventory.vue](../../../web/src/MarketInventory.vue) | [38](../../../web/src/MarketInventory.vue#L38) | confirm | 仅源码，避免触发操作 |
| [MarketInventory.vue](../../../web/src/MarketInventory.vue) | [83](../../../web/src/MarketInventory.vue#L83) | Drawer | 源码与公共样式，实例按截图核对 |
| [ModelPanel.vue](../../../web/src/ModelPanel.vue) | [383](../../../web/src/ModelPanel.vue#L383) | Drawer | 源码与公共样式，实例按截图核对 |
| [Overview.vue](../../../web/src/Overview.vue) | [58](../../../web/src/Overview.vue#L58) | Drawer | 源码与公共样式，实例按截图核对 |
| [Overview.vue](../../../web/src/Overview.vue) | [64](../../../web/src/Overview.vue#L64) | Drawer | 源码与公共样式，实例按截图核对 |
| [ProfitCenter.vue](../../../web/src/ProfitCenter.vue) | [223](../../../web/src/ProfitCenter.vue#L223) | Drawer | 源码与公共样式，实例按截图核对 |
| [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | [184](../../../web/src/RuntimeControl.vue#L184) | Drawer | 源码与公共样式，实例按截图核对 |
| [SecuritySearch.vue](../../../web/src/SecuritySearch.vue) | [113](../../../web/src/SecuritySearch.vue#L113) | Drawer | 源码与公共样式，实例按截图核对 |
| [SimulationCenter.vue](../../../web/src/SimulationCenter.vue) | [121](../../../web/src/SimulationCenter.vue#L121) | confirm | 仅源码，避免触发操作 |
| [SimulationCenter.vue](../../../web/src/SimulationCenter.vue) | [125](../../../web/src/SimulationCenter.vue#L125) | prompt | 仅源码，避免触发操作 |
| [SimulationCenter.vue](../../../web/src/SimulationCenter.vue) | [127](../../../web/src/SimulationCenter.vue#L127) | prompt | 仅源码，避免触发操作 |
| [SimulationCenter.vue](../../../web/src/SimulationCenter.vue) | [333](../../../web/src/SimulationCenter.vue#L333) | Drawer | 源码与公共样式，实例按截图核对 |
| [StrategyCenter.vue](../../../web/src/StrategyCenter.vue) | [233](../../../web/src/StrategyCenter.vue#L233) | Drawer | 源码与公共样式，实例按截图核对 |
| [StrategyCenter.vue](../../../web/src/StrategyCenter.vue) | [240](../../../web/src/StrategyCenter.vue#L240) | Drawer | 源码与公共样式，实例按截图核对 |
| [StrategyCenter.vue](../../../web/src/StrategyCenter.vue) | [252](../../../web/src/StrategyCenter.vue#L252) | Drawer | 源码与公共样式，实例按截图核对 |
| [StrategyCenter.vue](../../../web/src/StrategyCenter.vue) | [264](../../../web/src/StrategyCenter.vue#L264) | Drawer | 源码与公共样式，实例按截图核对 |
| [StrategyContinuous.vue](../../../web/src/StrategyContinuous.vue) | [98](../../../web/src/StrategyContinuous.vue#L98) | confirm | 仅源码，避免触发操作 |
| [StrategyContinuous.vue](../../../web/src/StrategyContinuous.vue) | [107](../../../web/src/StrategyContinuous.vue#L107) | confirm | 仅源码，避免触发操作 |
| [TradeTrace.vue](../../../web/src/TradeTrace.vue) | [17](../../../web/src/TradeTrace.vue#L17) | Drawer | 源码与公共样式，实例按截图核对 |
| [ValidationDashboard.vue](../../../web/src/ValidationDashboard.vue) | [357](../../../web/src/ValidationDashboard.vue#L357) | Drawer | 源码与公共样式，实例按截图核对 |

## 按文件检查

| 源码 | 基线差异 | 静态表格数 | 特征 | 依赖的 Vue 组件 |
| --- | --- | --- | --- | --- |
| [AccountMenu.vue](../../../web/src/AccountMenu.vue) | 有变更 | 0 | — | Icon |
| [AccountPanel.vue](../../../web/src/AccountPanel.vue) | 一致 | 6 | 表单、选项、接口 | ForwardPanel、TradeTrace |
| [Analysis.vue](../../../web/src/Analysis.vue) | 一致 | 1 | 选项 | — |
| [App.vue](../../../web/src/App.vue) | 有变更 | 0 | 表单、选项、事件、接口 | CenterActivity、Icon、ModuleCenter、DataCenterOverview、IndependentCenter、ValidationDashboard、WorkspaceMenu、StudioCopyright、TerminalBar、RuntimeControl、AutonomousPanel、CollectionCenter、MarketOverview、Overview、SystemOverview、Workbench、AutomationPanel、BacktestPanel、HistoricalCenter、ModelPanel、ModelCenterV5、ModelTrainingLive、TrainingSetup、TrainingReadiness、TrainingReplay、FactorLab、StrategyCenter、StrategyContinuous、ValidationPanel、ProfitCenter、AccountPanel、SimulationCenter、Operations、JobsTable、DecisionReview |
| [AssetInventory.vue](../../../web/src/AssetInventory.vue) | 一致 | 0 | 选项、事件、接口 | BrowseGrid |
| [Attribution.vue](../../../web/src/Attribution.vue) | 一致 | 1 | 选项、接口 | — |
| [AutomationPanel.vue](../../../web/src/AutomationPanel.vue) | 一致 | 1 | 表单、选项、事件、接口 | MarketBacklog、ModelNetwork |
| [AutonomousPanel.vue](../../../web/src/AutonomousPanel.vue) | 一致 | 2 | 表单、选项、事件、接口 | Drawer、ProfitTable |
| [BacktestPanel.vue](../../../web/src/BacktestPanel.vue) | 一致 | 2 | 选项 | TradeTrace、EquityChart、Attribution、ForwardPanel |
| [Brand.vue](../../../web/src/Brand.vue) | 一致 | 0 | 图形 | — |
| [BrowseGrid.vue](../../../web/src/BrowseGrid.vue) | 一致 | 1 | 表单、选项 | — |
| [CenterActivity.vue](../../../web/src/CenterActivity.vue) | 一致 | 0 | 选项、事件 | Icon |
| [CenterGovernance.vue](../../../web/src/CenterGovernance.vue) | 一致 | 0 | 表单、选项、事件、接口 | ProfitTable |
| [centers.ts](../../../web/src/centers.ts) | 有变更 | 0 | — | — |
| [chartTheme.ts](../../../web/src/chartTheme.ts) | 有变更 | 0 | — | — |
| [CollectionCenter.vue](../../../web/src/CollectionCenter.vue) | 一致 | 5 | 表单、选项、接口 | CenterGovernance、DataStatus、MarketInventory、ProfitTable、Drawer |
| [data-center.css](../../../web/src/data-center.css) | 有变更 | 0 | 选项 | — |
| [data-workspace.css](../../../web/src/data-workspace.css) | 有变更 | 0 | 选项 | — |
| [DataBrowser.vue](../../../web/src/DataBrowser.vue) | 一致 | 0 | 表单、选项、事件、接口 | BrowseGrid |
| [DataCenterOverview.vue](../../../web/src/DataCenterOverview.vue) | 有变更 | 0 | 图形、表单、选项、事件、接口 | ProfitTable、AssetInventory、DataTrend |
| [dataNav.ts](../../../web/src/dataNav.ts) | 有变更 | 0 | 选项 | — |
| [DataStatus.vue](../../../web/src/DataStatus.vue) | 有变更 | 0 | 选项、事件、接口 | BrowseGrid |
| [DataTrend.vue](../../../web/src/DataTrend.vue) | 有变更 | 0 | 图形 | — |
| [DecisionReview.vue](../../../web/src/DecisionReview.vue) | 一致 | 0 | 表单、选项、接口 | — |
| [display.ts](../../../web/src/display.ts) | 一致 | 0 | 选项 | — |
| [Drawer.vue](../../../web/src/Drawer.vue) | 一致 | 0 | 选项 | Icon |
| [DubheBrand.vue](../../../web/src/DubheBrand.vue) | 一致 | 0 | — | — |
| [DynamicPools.vue](../../../web/src/DynamicPools.vue) | 一致 | 2 | 表单、选项、接口 | — |
| [equities.ts](../../../web/src/equities.ts) | 一致 | 0 | — | — |
| [EquityArchive.vue](../../../web/src/EquityArchive.vue) | 一致 | 1 | 表单、选项、接口 | EquityHistory |
| [EquityChart.vue](../../../web/src/EquityChart.vue) | 有变更 | 0 | 图形、选项 | Icon |
| [EquityHistory.vue](../../../web/src/EquityHistory.vue) | 一致 | 0 | 表单、接口 | Drawer、ProfitTable |
| [FactorLab.vue](../../../web/src/FactorLab.vue) | 有变更 | 16 | 图形、表单、选项、事件、接口 | — |
| [financial-interface.css](../../../web/src/financial-interface.css) | 有变更 | 0 | 选项 | — |
| [ForwardPanel.vue](../../../web/src/ForwardPanel.vue) | 一致 | 0 | 选项、接口 | — |
| [Gate.vue](../../../web/src/Gate.vue) | 一致 | 0 | — | Icon |
| [HistoricalCandles.vue](../../../web/src/HistoricalCandles.vue) | 一致 | 0 | 图形、选项 | — |
| [HistoricalCenter.vue](../../../web/src/HistoricalCenter.vue) | 一致 | 1 | 表单、选项、事件、接口 | Drawer、HistoricalResult |
| [HistoricalPlot.vue](../../../web/src/HistoricalPlot.vue) | 有变更 | 0 | 图形 | — |
| [HistoricalResult.vue](../../../web/src/HistoricalResult.vue) | 一致 | 5 | 表单、选项、接口 | Drawer、HistoricalPlot、HistoricalCandles |
| [HorizonPanel.vue](../../../web/src/HorizonPanel.vue) | 一致 | 4 | 表单、选项、接口 | Drawer、ModelDiagnostics |
| [Icon.vue](../../../web/src/Icon.vue) | 有变更 | 0 | 图形 | — |
| [IndependentCenter.vue](../../../web/src/IndependentCenter.vue) | 一致 | 0 | 选项、接口 | ProfitTable、Drawer |
| [interface.css](../../../web/src/interface.css) | 有变更 | 0 | — | — |
| [JobsTable.vue](../../../web/src/JobsTable.vue) | 一致 | 1 | 选项 | — |
| [kpi-emphasis.css](../../../web/src/kpi-emphasis.css) | 一致 | 0 | — | — |
| [main.ts](../../../web/src/main.ts) | 一致 | 0 | — | Portal |
| [MarketBacklog.vue](../../../web/src/MarketBacklog.vue) | 一致 | 0 | — | — |
| [MarketData.vue](../../../web/src/MarketData.vue) | 一致 | 1 | 表单、选项、事件、接口 | BrowseGrid |
| [MarketInventory.vue](../../../web/src/MarketInventory.vue) | 一致 | 0 | 表单、选项、接口 | Drawer、BrowseGrid |
| [MarketOverview.vue](../../../web/src/MarketOverview.vue) | 一致 | 1 | 图形、选项、接口 | EquityChart、Icon |
| [Metrics.vue](../../../web/src/Metrics.vue) | 一致 | 0 | 图形 | Icon |
| [model-workspace.css](../../../web/src/model-workspace.css) | 有变更 | 0 | 选项 | — |
| [ModelCenterV5.vue](../../../web/src/ModelCenterV5.vue) | 一致 | 6 | 表单、选项 | ModelTrainingLive、TrainingReadiness、ModelQuality、HistoricalPlot |
| [ModelDiagnostics.vue](../../../web/src/ModelDiagnostics.vue) | 一致 | 2 | 表单、选项、接口 | HistoricalPlot |
| [modelMetrics.ts](../../../web/src/modelMetrics.ts) | 一致 | 0 | 事件、接口 | — |
| [ModelNetwork.vue](../../../web/src/ModelNetwork.vue) | 一致 | 0 | 表单 | — |
| [ModelPanel.vue](../../../web/src/ModelPanel.vue) | 一致 | 7 | 图形、表单、选项 | Drawer、HorizonPanel、StabilityPanel、HistoricalPlot |
| [ModelQuality.vue](../../../web/src/ModelQuality.vue) | 一致 | 4 | 图形、表单、选项、事件、接口 | ModelDiagnostics |
| [ModelTrainingLive.vue](../../../web/src/ModelTrainingLive.vue) | 一致 | 0 | 表单、选项、事件 | HistoricalPlot、TrainingResources |
| [ModuleCenter.vue](../../../web/src/ModuleCenter.vue) | 有变更 | 0 | 事件 | Icon |
| [motion.css](../../../web/src/motion.css) | 一致 | 0 | — | — |
| [Operations.vue](../../../web/src/Operations.vue) | 有变更 | 1 | 表单、选项、事件、接口 | JobsTable、AutonomousPanel |
| [overview-shell.css](../../../web/src/overview-shell.css) | 有变更 | 0 | 选项 | — |
| [overview.css](../../../web/src/overview.css) | 有变更 | 0 | 选项 | — |
| [Overview.vue](../../../web/src/Overview.vue) | 一致 | 2 | 表单、选项 | JobsTable、Icon、Drawer、EquityChart、Gate、Metrics |
| [portal.css](../../../web/src/portal.css) | 有变更 | 0 | — | — |
| [Portal.vue](../../../web/src/Portal.vue) | 有变更 | 0 | 图形、表单、选项、接口 | Icon、DubheBrand、StudioCopyright、App |
| [priceAnalysis.ts](../../../web/src/priceAnalysis.ts) | 一致 | 0 | — | — |
| [PriceChart.vue](../../../web/src/PriceChart.vue) | 有变更 | 0 | 图形、表单、选项 | BrowseGrid |
| [ProfitCenter.vue](../../../web/src/ProfitCenter.vue) | 一致 | 1 | 表单、选项、事件、接口 | ProfitTable、ProfitChart、Drawer |
| [ProfitChart.vue](../../../web/src/ProfitChart.vue) | 有变更 | 0 | 图形 | — |
| [ProfitTable.vue](../../../web/src/ProfitTable.vue) | 一致 | 1 | 选项 | — |
| [Quotes.vue](../../../web/src/Quotes.vue) | 一致 | 0 | 表单、选项、接口 | BrowseGrid、PriceChart |
| [research.ts](../../../web/src/research.ts) | 有变更 | 0 | 选项 | — |
| [ReviewSeries.vue](../../../web/src/ReviewSeries.vue) | 一致 | 0 | 表单、选项、接口 | ProfitTable |
| [runtime.css](../../../web/src/runtime.css) | 有变更 | 0 | 选项 | — |
| [runtime.ts](../../../web/src/runtime.ts) | 一致 | 0 | — | — |
| [RuntimeControl.vue](../../../web/src/RuntimeControl.vue) | 有变更 | 3 | 表单、选项、事件、接口 | Drawer、Icon、TradingControl |
| [SecuritySearch.vue](../../../web/src/SecuritySearch.vue) | 一致 | 0 | 图形、表单、接口 | Drawer、EquityHistory |
| [shell.css](../../../web/src/shell.css) | 有变更 | 0 | 选项、事件 | — |
| [simulation-bus.ts](../../../web/src/simulation-bus.ts) | 一致 | 0 | 事件 | — |
| [simulation-dashboard.css](../../../web/src/simulation-dashboard.css) | 有变更 | 0 | 选项 | — |
| [simulation-feed.ts](../../../web/src/simulation-feed.ts) | 一致 | 0 | 接口 | — |
| [SimulationAnalysis.vue](../../../web/src/SimulationAnalysis.vue) | 一致 | 3 | 选项 | — |
| [SimulationCenter.vue](../../../web/src/SimulationCenter.vue) | 一致 | 10 | 图形、表单、选项、接口 | Drawer、SimulationDashboard、SimulationInsights |
| [SimulationCurve.vue](../../../web/src/SimulationCurve.vue) | 一致 | 0 | 选项 | HistoricalPlot |
| [SimulationDashboard.vue](../../../web/src/SimulationDashboard.vue) | 一致 | 2 | 表单、选项、接口 | SimulationCurve、SimulationAnalysis |
| [SimulationInsights.vue](../../../web/src/SimulationInsights.vue) | 一致 | 8 | 表单、选项、事件、接口 | HistoricalPlot、HistoricalCandles |
| [SnapshotTools.vue](../../../web/src/SnapshotTools.vue) | 一致 | 0 | 表单、选项、接口 | BrowseGrid |
| [StabilityPanel.vue](../../../web/src/StabilityPanel.vue) | 一致 | 4 | 表单、选项、事件、接口 | HistoricalPlot |
| [StrategyCenter.vue](../../../web/src/StrategyCenter.vue) | 一致 | 11 | 表单、选项、事件、接口 | Drawer、StrategyContinuous、StrategyPortfolio、EquityChart |
| [StrategyContinuous.vue](../../../web/src/StrategyContinuous.vue) | 一致 | 5 | 图形、表单、选项、事件、接口 | — |
| [StrategyPortfolio.vue](../../../web/src/StrategyPortfolio.vue) | 一致 | 5 | 选项 | — |
| [StudioCopyright.vue](../../../web/src/StudioCopyright.vue) | 一致 | 0 | — | — |
| [Summary.vue](../../../web/src/Summary.vue) | 一致 | 0 | 接口 | — |
| [SystemOverview.vue](../../../web/src/SystemOverview.vue) | 一致 | 1 | 选项、事件、接口 | Icon |
| [terminal.css](../../../web/src/terminal.css) | 一致 | 0 | 选项 | — |
| [TerminalBar.vue](../../../web/src/TerminalBar.vue) | 有变更 | 0 | — | Icon、AccountMenu、SecuritySearch |
| [theme.css](../../../web/src/theme.css) | 一致 | 0 | 选项 | — |
| [tokens.css](../../../web/src/tokens.css) | 有变更 | 0 | 选项 | — |
| [TradeTrace.vue](../../../web/src/TradeTrace.vue) | 一致 | 2 | 选项、接口 | Drawer |
| [TradingControl.vue](../../../web/src/TradingControl.vue) | 一致 | 1 | 表单、选项、接口 | Icon |
| [TrainingReadiness.vue](../../../web/src/TrainingReadiness.vue) | 有变更 | 0 | 选项、事件、接口 | MarketBacklog、ProfitTable |
| [TrainingReplay.vue](../../../web/src/TrainingReplay.vue) | 一致 | 0 | 表单、选项、接口 | HistoricalPlot |
| [TrainingResources.vue](../../../web/src/TrainingResources.vue) | 一致 | 0 | 选项 | — |
| [TrainingSetup.vue](../../../web/src/TrainingSetup.vue) | 一致 | 0 | 表单、选项 | ModelNetwork、Icon、TrainingReadiness |
| [validation-kpis.css](../../../web/src/validation-kpis.css) | 有变更 | 0 | 选项 | — |
| [validation.css](../../../web/src/validation.css) | 一致 | 0 | 选项 | — |
| [ValidationAnalytics.vue](../../../web/src/ValidationAnalytics.vue) | 一致 | 1 | 选项、事件 | ProfitTable、ValidationChart |
| [ValidationChart.vue](../../../web/src/ValidationChart.vue) | 有变更 | 0 | 图形、事件 | — |
| [ValidationDashboard.vue](../../../web/src/ValidationDashboard.vue) | 有变更 | 3 | 图形、表单、选项、事件、接口 | ProfitTable、Drawer、ValidationAnalytics、ValidationPlot、CenterActivity、Icon |
| [validationKpi.ts](../../../web/src/validationKpi.ts) | 有变更 | 0 | — | — |
| [ValidationPanel.vue](../../../web/src/ValidationPanel.vue) | 一致 | 4 | 选项、接口 | TradeTrace |
| [ValidationPlot.vue](../../../web/src/ValidationPlot.vue) | 一致 | 0 | 表单、选项、事件 | ValidationChart、Icon |
| [Workbench.vue](../../../web/src/Workbench.vue) | 一致 | 1 | 表单、选项、事件、接口 | DataBrowser、SnapshotTools、MarketInventory、DataStatus、CenterGovernance、MarketData、CollectionCenter、Quotes、EquityArchive、ReviewSeries、DynamicPools |
| [workflow.css](../../../web/src/workflow.css) | 一致 | 0 | 选项 | — |
| [workspace.css](../../../web/src/workspace.css) | 一致 | 0 | 选项 | — |
| [workspaceActivity.ts](../../../web/src/workspaceActivity.ts) | 一致 | 0 | 事件、接口 | — |
| [WorkspaceMenu.vue](../../../web/src/WorkspaceMenu.vue) | 有变更 | 0 | 选项 | Icon、DubheBrand |
