# 天枢量化页面清单

登录页和中心选择页使用 [Portal.vue](../../web/src/Portal.vue)。根地址显示登录页，登录后显示五个业务中心和两个快捷入口「运行总览」与「控制面板」。返回中心选择使用 `#/centers`，每个业务页使用 `#/<页面标识>`。本机模拟环境支持用户名和密码登录，默认授予研究员权限，也可使用服务端配置的角色名与对应访问令牌。页面只在内存中持有令牌。使用密码登录时，退出会撤销本次会话。

| 入口 | 首页 | 下属页面 |
| --- | --- | --- |
| 运行总览 | overview | 汇总五个中心的状态 |
| 数据管理中心 | data-center | 市场与证券、数据源与采集、行情与事件、时序数据治理、数据快照 |
| 模型研发中心 | model-center | 因子库、样本与标签、训练任务、模型版本、预测与核验 |
| 策略研究与验证中心 | validation-center | 策略研究与对比、连续组合与进化、历史回测、收益与成本验证、影子观察、策略准入与回退 |
| 模拟交易中心 | trading-center | 模拟账户、模拟交易计划、信号与委托、成交与对账、风险控制 |
| 系统运维中心 | system-center | 控制面板、任务与资源、权限与审计、系统设置与运维 |

[中心选择页](../../web/src/Portal.vue)和侧边栏共用[页面定义](../../web/src/research.ts)的分组、顺序和页面标识，共 31 个独立页面。卡片标题打开中心首页，下方菜单直接进入子页面。控制面板的快捷入口与系统运维中心中的入口指向同一页面。旧版中心链接通过[兼容映射](../../web/src/centers.ts)跳转。各角色的操作权限由服务端校验。

- [主工作区](../../web/src/App.vue) 固定顶部工具栏、侧边栏与底部状态栏，内容区独立滚动。底部显示请求状态、时区与运行环境。
- [顶部工具栏](../../web/src/TerminalBar.vue) 保留证券搜索、返回中心选择和账户菜单。按 Ctrl+K 聚焦搜索，在账户菜单中切换全屏。页面内的刷新操作仍由各业务页面提供。
- 选择页与工作区共用[登录用户下拉菜单](../../web/src/AccountMenu.vue)。点击右上角头像或用户名可查看角色、访问「权限与审计」或退出登录。工作区菜单还可切换全屏。方向键移动焦点，Esc 关闭并返回触发按钮，点击外部或焦点移出时收起。账号名称过长时，按钮省略超出的部分，菜单内换行显示全名。
- [侧边栏](../../web/src/WorkspaceMenu.vue) 点击中心名称打开中心首页，点击右侧箭头可单独展开或收起子菜单。「展开全部」同时显示所有页面。切换页面时自动展开所属中心，侧栏折叠偏好在当前浏览器保存。宽度不超过 900 像素时，使用左侧弹出菜单。
- [抽屉](../../web/src/Drawer.vue) 从右侧打开，支持关闭按钮、遮罩点击和 Esc。减少动态效果时取消滑入动画。
- 在 web 目录运行 `npm run build`，再运行 `node portal-acceptance.mjs`。可附加截图输出目录。该检查拦截所有网络请求，覆盖开发身份、角色令牌、本机账号、失败重试、长用户名、菜单、搜索、抽屉、返回和退出。真实服务的发布核验另行执行。

## 侧栏、面板与账号菜单

侧栏展开、折叠与窄屏弹出时均使用[共享阴影](../../web/src/tokens.css)和底色区分内容区。登录面板、中心卡片、工作区卡片、指标面板和抽屉取消外框。保留输入框、表格行、当前导航、告警和键盘焦点等必要标识。

查看脱敏截图 [选择页](../../artifacts/ui-review/rail-account/centers-1366.png)、[桌面账号菜单](../../artifacts/ui-review/rail-account/shell-menu-1366.png)、[窄屏账号菜单](../../artifacts/ui-review/rail-account/centers-menu-390.png)、[折叠侧栏](../../artifacts/ui-review/rail-account/folded.png)、[窄屏侧栏](../../artifacts/ui-review/rail-account/mobile-rail.png) 和 [数据管理中心](../../artifacts/ui-review/rail-account/data-center.png)。[长用户名](../../artifacts/ui-review/rail-account/isolated/14-long-name.png) 使用隔离测试账号。

本机 8888 使用 Chrome 研究员身份只读复测，详见[页面和视口检查](../../artifacts/ui-review/rail-account/review.json)及[发布资源比对](../../artifacts/ui-review/rail-account/published.json)。未在实体手机上操作，未执行任务变更、交易或风控命令。
