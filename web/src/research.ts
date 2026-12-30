export type Job = {
  id: string;
  state: string;
  note: string;
  created_at: string;
  run_id: string | null;
};
export type Metrics = {
  turnover: number;
  net_return: number;
  max_drawdown: number;
  trades: number;
  annual: number | null;
  volatility: number | null;
  rejects: number;
  final_usd: number;
  sharpe: number | null;
  fee_usd: number;
  impact_usd: number;
};
export type Period = {
  dates: string[];
  strategies: Record<
    string,
    { metrics: Metrics; nav: number[]; frozen: boolean }
  >;
};
export type Report = {
  run_id: string;
  competition?: Competition;
  coverage?: {
    eligible_cells: number;
    total_cells: number;
    excluded_cells: number;
    mature_oos: number;
    oos_dates: number;
    insufficient_days: number;
  };
  validation?: {
    costs: Record<
      string,
      {
        strategies: Record<string, { metrics: Metrics }>;
        comparable: boolean;
        excess: number | null;
        passed: boolean;
      }
    >;
    adjusted_interval: { low: number; high: number };
    mature_decisions: number;
    operational_costs_included: boolean;
    annual_cost_usd?: number | null;
    after_operations_return?: number | null;
    after_operations_excess?: number | null;
    execution?: Record<
      string,
      { comparable: boolean; excess: number | null; passed: boolean }
    >;

    evolution: { full: number; incremental: number; difference: number };
    blockers: string[];
  };
  backtest: Period;
  paper: Period;
  paths?: Record<string,{mature:number;pending:number}>;
  snapshot: {
    created?: string;
    snapshot: string;
    schema?: number;
    symbols: string[];
    calendar?: string;
    source: string;
    start: string;
    end: string;
    rows: number;
  };
  diagnostics: {
    hit_rate: number;
    up_share: number;
    predicted_up_share?: number;
    majority_accuracy?: number;
    balanced_accuracy?: number | null;
    auc?: number | null;
    mcc?: number;
    direction_ok?: boolean;
    mae: number;
    count: number;
    rank_ic?: Record<string, number>;
    brier?: number;
  };
  forward_days: number;
  reconciled: boolean;
  interval: { low: number; high: number; excess: number };
  gate: { status: string; reason: string };
  limits: string[];
  stress: Record<string, Metrics>;
  models: (Evidence["models"][number] & {
    sequence?: {kind:string;width:number;best_epoch:number;parameters:number;loss:number;
      trials:{kind:string;loss:number;parameters:number;best_epoch:number;resumed_epochs:number;epochs:{training:number[];validation:number[]}[]}[]}|null;
    mixture?: {experts:string[];regions:{days:number;weights:number[]}[];weight_samples:number;calibration_samples:number;penalty?:{risk:number;dispersion:number;rank_ic:N}}|null;
    resources?: {device:string;gpu?:string;amp:boolean;peak_gpu_mb?:number;fallback?:string};
    fit_seconds?:number;
    predict_seconds?:number;
    training_loss?:{epoch:number;training:number[];validation:number[];lr?:number}[];
    update?: { recent: number; replay: number; last_consumed: string };
    diagnostics?: Report["diagnostics"];
    samples?: Record<string, number>;
    reload_match?: boolean;
    psi?: Record<string, number>;
  })[];
  pending: number;
  finished: string;
  runtime_seconds: number;
  protocol: {
    learning?: {periods:number[];band_bp:number;engine:string;network?:string;window:number;version:string;min_regime_days?:number};
    version: string;
    axis?: string[];
    names?: string[];
    seed?: number;
    source_sha256?: string;
    parent_run?: string | null;
    fee_usd: number;
    adverse_bps: number;
    top_k: number;
    primary: string;
    benchmark: string;
    annual_cost_usd?: number | null;
    target_exposure?: number;
    capital_usd: number;
    epochs: number;
    core: string;
    max_drawdown_freeze: number;
    gross_budget: number;
    weight_cap: number;
    max_participation_adv20: number;
    horizon: number;
    window: number;
  };
};
export type Fill = {
  reason: string;
  id: string;
  day: string;
  decision: string;
  symbol: string;
  price_cents: number;
  quantity: number;
  cash_cents: number;
  fee_cents: number;
  impact_cents: number;
};
export type Trace = {
  prediction: {
    decision: string;
    as_of: string;
    model: string;
    symbol: string;
    probability: number;
    expected_return: number;
    observed_return: number | null;
    ready_at: string | null;
  };
  decision?: { reason: string };
  raw: Detail["raw"] & { high: number; low: number };
  factors: Detail["factors"];
};
export type Archive = {
  available: boolean;
  training_restriction?: string | null;
  expected_sessions: number;
  index: { start: string; end: string; rows: number };
  members: {
    tickers: number;
    observed: number;
    end: string;
    full_ohlcv: number;
    missing: number;
  };
};
export const names: Record<string, string> = {
  ensemble: "融合策略",
  equal: "等权组合",
  spy: "SPY 持有",
  momentum: "动量",
  cash: "现金",
  lightgbm: "LightGBM（轻量梯度提升树）",
  tcn: "TCN（时序卷积网络）",
  incremental: "增量候选",
  ridge: "岭回归",
  linear: "线性模型",
  logistic: "逻辑回归",
  random: "随机选股",
  low_vol: "低波动",
  ma: "均线",
  moving_average: "均线",
};
export const states: Record<string, string> = {
  queued: "排队中",
  running: "进行中",
  failed: "失败",
  done: "已完成",
  cancelled: "已取消",
  paused: "已暂停",
};
export type Snapshot = {
  training_restriction?: string | null;
  created?: string;
  snapshot: string;
  schema?: number;
  source: string;
  start: string;
  end: string;
  rows: number;
  symbols: string[];
  quality: string;
};
export type Refusal = {
  decision: string;
  day: string;
  symbol?: string;
  reason: string;
};
export type Evidence = {
  snapshot: string;
  cash: number;
  positions: Record<string, number>;
  ledger_ok: boolean;
  report: string;
  rejected: Refusal[];
  instruments: string[];
  models: {
    model: string;
    best_epoch: number;
    parameters: number;
    parent: string | null;
    calibrated: boolean;
    boundaries: Record<string, [string, string, number]>;
  }[];
};
export type Detail = {
  raw: { symbol: string; open: number; close: number; volume: number };
  factors: Record<string, number | string>;
};

export const groups = [
  { label: "运行总览", icon: "grid", items: [["overview", "运行总览"]] },
  {
    label: "数据管理中心",
    icon: "data",
    items: [
      ["data-center", "数据总览"],
      ["browser", "数据浏览器"],
      ["market", "市场与证券"],
      ["prices", "行情与事件"],
      ["sources", "数据源与采集"],
      ["quality", "数据质量与治理"],
      ["snapshots", "数据快照与版本"],
    ],
  },
  {
    label: "模型研发中心",
    icon: "model",
    items: [
      ["model-center", "模型研发中心"],
      ["factors", "因子库"],
      ["samples", "样本与标签"],
      ["jobs", "训练任务"],
      ["models", "模型版本"],
      ["forecast", "预测与核验"],
    ],
  },
  {
    label: "策略研究与验证中心",
    icon: "chart",
    items: [
      ["validation-center", "策略研究与验证中心"],
      ["strategy", "策略研究与对比"],
      ["portfolio", "连续组合与进化"],
      ["backtest", "历史回测"],
      ["profit", "收益与成本验证"],
      ["shadow", "影子观察"],
      ["admission", "策略准入与回退"],
    ],
  },
  {
    label: "模拟交易中心",
    icon: "wallet",
    items: [
      ["trading-center", "模拟交易中心"],
      ["account", "模拟账户"],
      ["plan", "模拟交易计划"],
      ["signals", "信号与委托"],
      ["journal", "成交与对账"],
      ["risk", "风险控制"],
    ],
  },
  {
    label: "系统运维中心",
    icon: "panel",
    items: [
      ["system-center", "系统运维中心"],
      ["runtime", "控制面板"],
      ["resources", "任务与资源"],
      ["audit", "权限与审计"],
      ["settings", "系统设置与运维"],
    ],
  },
] as const;
export type Page = (typeof groups)[number]["items"][number][0];
export const pages: readonly (readonly [Page, string])[] = groups.flatMap<
  readonly [Page, string]
>((g) => g.items);
export const gates: Record<string, string> = {
  rejected: "未通过",
  quarantined: "已隔离",
  candidate: "候选",
  review_required: "待复核",
};
export type Api = <T>(path: string, options?: RequestInit) => Promise<T>;
export type Phase = "backtest" | "paper";
export type Ledger = {
  events: Fill[];
  receivable_usd?: number;
  cash_usd: number;
  frozen_reason?: string;
};
export type Run = { report: Report; ledger: Ledger; evidence: Evidence };
const currency = new Intl.NumberFormat("en-US", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
export const money = (x: number) => currency.format(x);
const sign = (x: number) => (x > 0 ? "+" : "");
export const dollars = (x: number) =>
  (x < 0 ? "-" : sign(x)) + "$" + money(Math.abs(x));
export const pct = (x?: number | null, signed = false) =>
  x == null ? "—" : (signed ? sign(x) : "") + (x * 100).toFixed(2) + "%";
export const pp = (x?: number | null) =>
  x == null ? "—" : sign(x) + (x * 100).toFixed(2);
export const tone = (x?: number | null) => (!x ? "" : x > 0 ? "plus" : "minus");
export const costs = (m: Metrics) => m.fee_usd + m.impact_usd;
export const when = (date: string) =>
  new Date(date).toLocaleString("zh-CN", { hour12: false });
export const limit = (r: Report) => r.protocol.max_drawdown_freeze ?? 0.25;
export const version = (r: Report) =>
  r.protocol.version.replace(/^AFM-([\d.]+).*$/, "AFM $1");
export const source = (s: { source: string }) =>
  s.source.includes("历史归档") ? "归档子集" : s.source;
export const comparable = (p: Period, key = "equal") =>
  !!p.strategies[key]?.metrics.trades;
export const comparablePair = (p: Period, key = "ensemble") =>
  comparable(p) &&
  !p.strategies.equal.frozen &&
  comparable(p, key) &&
  !p.strategies[key].frozen;
export const excess = (p: Period, key = "ensemble") =>
  comparablePair(p, key)
    ? p.strategies[key].metrics.net_return -
      p.strategies.equal.metrics.net_return
    : null;
export function drawdowns(values: number[]) {
  let peak = 0;
  return values.map((v) => {
    peak = Math.max(peak, v);
    return peak > 0 ? 1 - v / peak : 0;
  });
}
export function segments(r: Report) {
  // Carry the preceding close into each fold so inter-fold moves are counted exactly once.
  function part(p: Period, start: number, end: number, title: string) {
    const path = (key: string) =>
      p.strategies[key].nav.slice(Math.max(0, start - 1), end);
    const nav = path("ensemble"),
      gain = nav.at(-1)! - nav[0],
      net = gain / nav[0];
    const eq = comparablePair(p) ? path("equal") : null;
    const equal = eq ? eq.at(-1)! / eq[0] - 1 : null;
    return {
      title,
      first: p.dates[start],
      last: p.dates[end - 1],
      gain,
      net,
      equal,
      diff: equal == null ? null : net - equal,
      dd: Math.max(...drawdowns(nav)),
      nav,
      initial: nav[0],
    };
  }
  const rows = [];
  for (let i = 0; i < r.backtest.dates.length; i += 252) {
    rows.push(
      part(
        r.backtest,
        i,
        Math.min(i + 252, r.backtest.dates.length),
        "回测第 " + (1 + i / 252) + " 段",
      ),
    );
  }
  rows.push(part(r.paper, 0, r.paper.dates.length, "独立历史模拟"));
  return rows;
}
export function gateHint(r: Report) {
  const d = r.diagnostics;
  if (
    r.gate.status === "rejected" &&
    d.direction_ok === false &&
    d.hit_rate === d.majority_accuracy &&
    (excess(r.backtest) ?? 0) > 0 &&
    r.backtest.strategies.ensemble.metrics.max_drawdown < limit(r)
  )
    return "方向准确率与基线均为 " + pct(d.hit_rate) + "。";
  return r.gate.reason;
}
export function exportRun({ report, evidence }: Run) {
  const url = URL.createObjectURL(
    new Blob([evidence.report], { type: "text/markdown;charset=utf-8" }),
  );
  const link = document.createElement("a");
  link.download = "AFQ-" + report.run_id + ".md";
  link.href = url;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

type N = number | null;
type Result = {
  count: number;
  ece: N;
  groups: N[];
  long_short: N;
  probability_std: N;
  accuracy: N;
  balanced_accuracy: N;
  precision: N;
  recall: N;
  f1: N;
  mcc: N;
  auc: N;
  pr_auc: N;
  brier: N;
  logloss: N;
  mae: N;
  rmse: N;
  ic: N;
  rank_ic: N;
  icir: N;
  up_share: N;
  predicted_up_share: N;
  degenerate: boolean;
  reasons: string[];
  calibration: { count: number; probability: N; observed: N }[];
};
type FollowupBook = {
  net_return: N;
  max_drawdown: N;
  trades?: number;
  frozen?: boolean;
};
type FollowupPeriod = {
  absolute: Result;
  relative: Result;
  conditional: FollowupBook;
  equal: FollowupBook;
};
type Competition = {
  regimes?: Record<string, Record<string, Result>>;
  incremental_checks?: Record<string, boolean>;
  blockers: string[];
  incremental_eligible: boolean;
  models: Record<string, Result>;
  paper: Record<string, Result>;
  followup?: {
    state: string;
    blockers: string[];
    backtest: FollowupPeriod;
    paper: FollowupPeriod;
  };
  horizons: Record<
    string,
    {
      mae: N;
      excess_mae: N;
      rank_ic: N;
      volatility_mae: N;
      drawdown_mae: N;
      coverage: N;
      three_accuracy: N;
      three_counts?: Record<string,number>;
      garch_mae?: N;
      net_mae: N;
    }
  >;
  factors: {
    name: string;
    ic: N;
    rank_ic: N;
    stability: N;
    long_short: N;
    decay: Record<string, N>;
    selected: boolean;
    redundant_with: string | null;
  }[];
  robustness: {
    dsr: N;
    pbo: N;
    metrics: Record<
      string,
      {
        win_rate: N;
        expected_daily: N;
        payoff: N;
        profit_factor: N;
        longest_loss: N;
        information_ratio: N;
        expected_shortfall: N;
        cost_fraction: N;
        mean_exposure: N;
        max_exposure: N;
        operating_scenarios: Record<string, N>;
      }
    >;
    capacity: Record<
      string,
      {
        participation: N;
        spread_bp: number;
        impact_bp: number;
        passed: boolean;
        strategies: Record<string, Metrics>;
      }
    >;
    attribution: Record<string, N> | null;
  };
};
export type Pool = {
  source_start: string;
  source_end: string;
  available: boolean;
  snapshot: string;
  market: string;
  start: string;
  end: string;
  protocol: string;
  pools: {
    size: string;
    train_samples: N;
    predictions: N;
    actuals: N;
    min_pool: N;
    max_pool: N;
    unique_symbols: N;
    auc: N;
    rank_ic: N;
    up_share: N;
    degenerate: boolean;
    net_return: N;
    max_drawdown: N;
    equal_return: N;
    blocked: string;
    replay_match: boolean;
    seconds: N;
    peak_mb: N;
  }[];
};
export type Workbench = {
  role: "dev" | "research" | "viewer" | "risk" | "trader" | "validator";
  version: string;
  protocol: string;
  storage: string;
  free_bytes: N;
  worker_age: N;
  active_lease: boolean;
  python: string;
  rust: boolean;
  required_days: number;
  registry: {
    run_id: string;
    state: string;
    version: number;
    reason: string;
  }[];
};
export type Ops = {
  container_memory_mb?: N;
  max_memory_mb?: N;
  container_cpus?: N;
  cpu_count: N;
  collector?: string | null;
  cpu_cores?: N;
  cpu_utilization?: N;
  memory_free_mb?: N;
  gpu_utilization?: N;
  cpu_limit: N;
  memory_mb: N;
  gpu_available: boolean | null;
  gpu_name?: string | null;
  gpu_free_mb?: N;
  gpu_total_mb?: N;
  cuda?: string | null;
  train_device?: string | null;
  min_free_mb: N;
  max_seconds: N;
  training_concurrency: N;
  backup?: { available: boolean; verified_at?: string; runs: N; snapshots?: N; backup_id?: string } | null;
};
export type GlobalRisk = { frozen: boolean; version: number; reason: string };
export type Account = {
  initialized: boolean;
  managed?: boolean;
  version: number;
  run_id: string;
  last_day: string;
  nav_cents: number;
  cash_cents: number;
  receivable_cents: number;
  positions: Record<string, number>;
  qualified_days: number;
  matured: number;
  pending: number;
  outstanding?: { due: string } | null;
  frozen_reason: string;
  net_return: N;
  daily_return: N;
  max_drawdown: N;
  gross_exposure: N;
  loss_streak: N;
  daily_pnl_cents: N;
};
export const roles = {
  dev: "本地开发",
  research: "研究员",
  viewer: "只读",
  risk: "独立风控",
  trader: "模拟交易员",
  validator: "独立验证员",
};
export const stages: Record<string, string> = {
  candidate: "候选",
  rejected: "未通过准入",
  shadow: "影子观察",
  validated: "已验证",
  paper: "获准模拟",
  quarantined: "已隔离",
};
export const decimal = (n?: N, d = 4) => (n == null ? "—" : n.toFixed(d));
