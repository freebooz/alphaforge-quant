# AlphaForge Quant 公开系统设计调研

检索与适用性复核日期为 2026 年 12 月 25 日。本次对照 20 个交易或研究系统的公开资料，覆盖开源框架、研究平台、交易终端和券商模拟服务。另查数据时点、模型登记和样本外评价资料。商业平台的非公开实现、完整市场覆盖与策略盈利性均无法从这些资料认定。

## 对本项目影响最大的五个设计选择

1. **独立时钟**。行情所属日、供应商声明可见时间、服务收到时间、预测落盘时间、成交参考时点和到期核验日期分别记录。纽约交易日历决定提前收盘、月末与下个开盘。网页刷新频率与交易频率无关。
2. **训练和预测并行运行**。数据库记录调度意图。独立 worker 完成全量训练、冻结模型、历史增量对照和独立复算。API 内的轻量后台任务负责日线与模拟账户。新模型默认进入独立观察账户，旧账户保留持仓、资金和历史。
3. **目标、委托、成交分开**。每日排名用于观察。月末将策略权重转换为固定股数，取得模拟准入后才能产生委托。日线到达后用下一交易日开盘价、已知成交量限制、滑点、费用与开盘风控重建成交。日线不能还原排队与盘口。
4. **前瞻证据独立**。比较最近连续 126 个合格影子日，复算冻结模型预测和已到期收益。按相同时钟比较影子组合与等权组合，检查实际成交、风险、方向退化、配对分块抽样区间，再由独立验证员决定。重训、补录、回放均不能生成审批记录。
5. **异常有明确结果**。重复批次必须字节相同。断档停在缺失交易日。新旧行情有冲突时拒绝覆盖。账户推进前使用昨日记录核对余额、持仓、权益、委托和账本指纹。冻结会撤销在途委托并中断合格观察期。未建仓的基准单列原因。

## 二十个系统的公开设计与采用边界

### 研究、数据与模型

1. [Microsoft Qlib · OnlineManager](https://qlib.readthedocs.io/en/latest/component/online.html) 将日常在线任务与历史模拟分开。对应本项目的自动任务、候选模型和历史回放，暂未实现跨任务持续微调。
2. [PyBroker · Walkforward Analysis](https://www.pybroker.com/en/latest/notebooks/6.%20Training%20a%20Model.html) 以时间窗推进训练与验证。本项目采用三个扩展样本外窗口，并单列末段模拟和标签成熟间隔。
3. [Freqtrade · 前视检查](https://www.freqtrade.io/en/stable/lookahead-analysis/) 与 [FreqAI · 训练周期和失效配置](https://www.freqtrade.io/en/stable/freqai-parameter-table/) 分别提供截断比较和独立重训周期的思路。本项目在五个模型的两个时间点重建特征和推理。当前按有效交易日调度，模型年龄硬上限仍需独立校准。
4. [Zipline Reloaded · Bundles](https://zipline.ml4trading.io/bundles.html) 保留按时间标识的数据导入版本。本项目增加父快照、日线摘要、登记时刻和上游分段证据。同日新版本暂时拒绝覆盖。
5. [VectorBT · Orders](https://vectorbt.dev/api/portfolio/orders/) 以可查询记录分析交易。本项目用分年账本复算收益、笔数、费用和拒绝原因，保留逐日串行风控。
6. [FinRL · Environment Layer](https://finrl.readthedocs.io/en/latest/finrl_meta/Environment_layer.html) 将资金和交易成本作为环境约束。当前只使用确定性模拟和监督学习，没有接入强化学习探索。

### 从策略到执行

7. [QuantConnect LEAN · 分层框架](https://www.quantconnect.com/docs/v2/writing-algorithms/algorithm-framework/overview)、[时间片](https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/time-modeling/timeslices) 和 [训练调度](https://www.quantconnect.com/docs/v2/writing-algorithms/machine-learning/training-models) 区分证券池、信号、组合、风控、执行与异步训练。项目分别由数据模块、模型、signals、execution、jobs 负责。
8. [NautilusTrader · 对账](https://nautilustrader.io/docs/latest/concepts/execution/reconciliation/) 与 [事件溯源](https://nautilustrader.io/docs/latest/concepts/event_sourcing/) 强调启动和运行时的状态核验。本项目从上次日结记录验证当前账本，外部券商对账不在此次范围内。
9. [Backtrader · 委托匹配](https://www.backtrader.com/docu/order-creation-execution/order-creation-execution/) 将决策与下一根行情的可成交时点分开。采用收盘决策、下一日开盘模拟。
10. [Backtesting.py · 订单时机](https://kernc.github.io/backtesting.py/doc/backtesting/backtesting.html) 区分下一根开盘和当根收盘撮合。项目固定一种执行协议，禁止查看开盘价后再反算应买股数。
11. [RQAlpha · 扩展接口](https://rqalpha.readthedocs.io/zh-cn/latest/development/basic_concept.html) 将事件源、数据源与扩展模块分离。文件、HTTP、公开归档共用日线校验与账户更新。
12. [VeighNa · 组合策略](https://www.vnpy.com/docs/cn/community/app/portfolio_strategy.html) 单独管理初始化、交易状态、订单与持仓。本项目区分暂停调度、冻结账户与隔离模型，三项操作的影响不同。
13. [天勤 TqSdk · 目标持仓](https://tqsdk-python.readthedocs.io/en/latest/usage/targetpostask.html) 通过目标仓位管理委托。项目仅计算股票组合差额，不引入期货追单和保证金规则。
14. [LumiBot · 生命周期](https://lumibot.lumiwealth.com/lifecycle_methods.html) 将交易迭代和开收盘事件区分开来。项目按 XNYS 实际交易日推进，时间以 UTC 留痕。
15. [Hummingbot · 架构](https://hummingbot.org/strategies/v2-strategies/) 区分控制策略与执行单元。项目将信号生成和撮合分离，不接入加密资产交易连接器。
16. [WonderTrader · 手续费模板](https://wondertrader.github.io/wondertrader/) 提供按实际成交核算费用的参考。项目逐笔记录佣金及价格冲击，尚未接入具体券商费率。

### 组合构建、风险和模拟边界

17. [QSTrader](https://www.quantstart.com/qstrader/) 支持按计划再平衡。项目采用交易月末产生目标组合，持续监测风险。
18. [pysystemtrade · 参数默认值](https://github.com/pst-group/pysystemtrade/blob/develop/sysdata/config/defaults.yaml) 公开波动率目标与风险约束配置。当前固定总敞口、单股上限与冻结阈值，波动率目标保留为独立候选实验。
19. [Alpaca · 模拟交易](https://docs.alpaca.markets/us/docs/paper-trading) 说明模拟成交对延迟、流动性等因素的局限。本项目将历史回放与后续真实时间观察分开，避免从模拟收益外推。
20. [IBKR · 模拟账户限制](https://www.interactivebrokers.com/support/faq/content/limitations-paper-trading-account-35807733) 说明模拟撮合的数据深度限制。本项目只有日线，无法验证盘口、排队顺序及毫秒延迟。

## 数据与方法资料

- [SP500-data 数据说明](https://github.com/Johnbrick123/sp500-data) 提醒不同来源价格调整方式不同，停牌补值不可成交。对已登记归档仅处理指定标的、可核对公司行动且来自相同口径的记录。只允许研究用途，不转售或再发布源数据。
- [SEC EDGAR 接口](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) 和 [FRED 实时区间](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html) 支持区分报告期间与当时可获得的版本。财务及宏观特征仍待接入。
- [MLflow · 模型登记](https://mlflow.org/docs/latest/ml/model-registry/workflow) 与 [TimeSeriesSplit · gap](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html) 分别用于核对模型版本管理和时间隔离。没有新增这两个运行依赖。
- [Bailey 等 · 回测过拟合概率](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf) 提醒多次筛选会影响验证可信度。当前只报告预登记组合与配对抽样区间，没有宣称已计算 PBO 或校正全部多重试验。
- [DoubleAdapt](https://arxiv.org/abs/2306.09862) 与 [MetaDA](https://arxiv.org/abs/2401.03865) 分别作为数据适配与历史任务检索的后续研究方向。本次未复现两篇论文。

## 下一轮验收顺序

先在独立、获授权的及时日线上跑满影子窗口，并保留失败候选。再处理按日变化的训练证券池、退市退出、分区封存和跨批次试验总账。最后比较更复杂模型，预先约定数据成本、训练预算、失败条件及回退方案。任何新增模块均不得绕开模拟准入。
