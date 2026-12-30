# 当前工作台组件清单

| 用途 | 现有实现 | 使用范围 |
| --- | --- | --- |
| 导航与入口 | [Portal](../../web/src/Portal.vue)、[App](../../web/src/App.vue)、[WorkspaceMenu](../../web/src/WorkspaceMenu.vue) | 复用登录、选择中心、路由、折叠和窄屏导航 |
| 顶栏和检索 | [TerminalBar](../../web/src/TerminalBar.vue)、[SecuritySearch](../../web/src/SecuritySearch.vue)、[AccountMenu](../../web/src/AccountMenu.vue) | 身份、搜索、键盘快捷操作 |
| 品牌和图标 | [DubheBrand](../../web/src/DubheBrand.vue)、[Icon](../../web/src/Icon.vue) | 共享标志和图标 |
| 详情与表格 | [Drawer](../../web/src/Drawer.vue)、[ProfitTable](../../web/src/ProfitTable.vue) | 关闭返回焦点、横向滚动、空值显示 |
| 数据域 | [Workbench](../../web/src/Workbench.vue)、[EquityHistory](../../web/src/EquityHistory.vue) | 市场内容、顶部与列表共享的证券日线详情 |
| 展示与订阅 | [research.ts](../../web/src/research.ts)、[display.ts](../../web/src/display.ts)、[workspaceActivity.ts](../../web/src/workspaceActivity.ts) | 金融格式、编号、状态变动通知 |
| 走势图 | [DataTrend](../../web/src/DataTrend.vue)、[HistoricalPlot](../../web/src/HistoricalPlot.vue) | 采集指标和历史序列，明确标出时间和数据单位 |

旧版参考中的 DataTable、components.css 与 chartTheme.ts 未随当前五中心版本提供。现行实现请先核对上表和源文件，避免引用旧版专有接口。
