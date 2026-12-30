# 修改清单与功能保护

以下按前后文件 SHA-256 建立清单。工作区在验收期间有并行变更，基线差异中也包括其他工作。哈希见 [基线](components-before.json) 与 [复核](components-after.json)。

## 本轮界面调整

| 源文件 | 调整目的 | 复用范围 |
| --- | --- | --- |
| [tokens.css](../../../web/src/tokens.css) | 统一画布、字阶、行高、边框和状态色的变量 | 共享框架或图形 |
| [interface.css](../../../web/src/interface.css) | 正文和控件对比度、焦点与可读性 | 共享框架或图形 |
| [overview-shell.css](../../../web/src/overview-shell.css) | 导航、可用宽度、选中项与窄屏排布 | 共享框架或图形 |
| [financial-interface.css](../../../web/src/financial-interface.css) | 金额列、表格、控件、抽屉和紧凑布局 | 共享框架或图形 |
| [TerminalBar.vue](../../../web/src/TerminalBar.vue) | 监听可用宽度，使当前中心在滚动菜单内可见 | 共享框架或图形 |
| [overview.css](../../../web/src/overview.css) | 运行总览中卡片等高、状态与信息密度 | 运行总览 |
| [data-center.css](../../../web/src/data-center.css) | 入库指标、覆盖卡与数据总览对齐 | 数据管理 |
| [data-workspace.css](../../../web/src/data-workspace.css) | 长字段、筛选、分组和表格滚动 | 数据管理 |
| [model-workspace.css](../../../web/src/model-workspace.css) | 研发指标层级、训练面板与长文本 | 模型研发 |
| [FactorLab.vue](../../../web/src/FactorLab.vue) | 因子研究页控件与表格布局 | 模型研发 |
| [simulation-dashboard.css](../../../web/src/simulation-dashboard.css) | 模拟账户指标、余额和详情分区 | 模拟交易 |
| [runtime.css](../../../web/src/runtime.css) | 控制面板与状态分区，限制窄屏横向挤压 | 系统运维 |
| [validation-kpis.css](../../../web/src/validation-kpis.css) | 统一图表、四卡、证据表的行高和边线，收紧矮屏间距 | 策略验证 |
| [ValidationDashboard.vue](../../../web/src/ValidationDashboard.vue) | 标题与指标信息层级，保留筛选和明细事件 | 策略验证 |
| [chartTheme.ts](../../../web/src/chartTheme.ts) | 复用 ECharts 调色、坐标轴、提示框和图例 | 共享框架或图形 |
| [ValidationChart.vue](../../../web/src/ValidationChart.vue) | 策略、基准、回撤独立色，末端标记对应有效样本 | 策略验证 |
| [HistoricalPlot.vue](../../../web/src/HistoricalPlot.vue) | 复用收益和基准色，保持历史时间序列 | 回测与收益验证 |
| [ProfitChart.vue](../../../web/src/ProfitChart.vue) | 统一回报、成本和对照曲线配色 | 回测与收益验证 |
| [PriceChart.vue](../../../web/src/PriceChart.vue) | 行情图主题、坐标与提示 | 数据管理 |
| [EquityChart.vue](../../../web/src/EquityChart.vue) | 历史证券曲线和坐标样式 | 数据管理 |
| [DataTrend.vue](../../../web/src/DataTrend.vue) | 数据趋势图网格与信息色 | 数据管理 |

## 验收代码

| 文件 | 用途 |
| --- | --- |
| [scripts/ui-v4.mjs](../../../scripts/ui-v4.mjs) | 新增，菜单、子视图、布局、样式及截图采集 |
| [scripts/ui-v4-charts.mjs](../../../scripts/ui-v4-charts.mjs) | 新增，隔离构建下的坐标与数值复核 |
| [web/visual-acceptance.mjs](../../../web/visual-acceptance.mjs) | 扩展只读交互、脱敏和 V4 输出 |
| [web/portal-acceptance.mjs](../../../web/portal-acceptance.mjs) | 导航尺寸与入口行为核对 |

## 同期变化及保护范围

其余存在哈希差异的文件包括 [AccountMenu.vue](../../../web/src/AccountMenu.vue)、[App.vue](../../../web/src/App.vue)、[centers.ts](../../../web/src/centers.ts)、[DataCenterOverview.vue](../../../web/src/DataCenterOverview.vue)、[dataNav.ts](../../../web/src/dataNav.ts)、[DataStatus.vue](../../../web/src/DataStatus.vue)、[Icon.vue](../../../web/src/Icon.vue)、[ModuleCenter.vue](../../../web/src/ModuleCenter.vue)、[Operations.vue](../../../web/src/Operations.vue)、[portal.css](../../../web/src/portal.css)、[Portal.vue](../../../web/src/Portal.vue)、[research.ts](../../../web/src/research.ts)、[RuntimeControl.vue](../../../web/src/RuntimeControl.vue)、[shell.css](../../../web/src/shell.css)、[TrainingReadiness.vue](../../../web/src/TrainingReadiness.vue)、[validationKpi.ts](../../../web/src/validationKpi.ts)、[WorkspaceMenu.vue](../../../web/src/WorkspaceMenu.vue)。清单记录实际交付快照，不将其他会话的修改计成本轮独立工作。

已有业务入口通过 research.ts、App.vue 与菜单状态核对。工作区选择页在并行变更中改为登录直达运行总览，原 #/centers 兼容跳转仍保留。模型、策略、回测和交易数据由现有接口提供。此轮界面工作没有修改后端计算、数据库或权限规则，也没有开启实盘。项目同时更新了自主任务和发布相关文件。当前发布包含在源码指纹内的并行改动。

仅取真实模拟环境数据截图。浏览器实测拦截写请求，离线回放专用于验证状态变化，未用来填充验收截图。未向服务提交任务、修改授权、恢复版本、变更账户或执行订单。
