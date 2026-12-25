export type Job = {
  id: string;
  state: string;
  note: string;
  created_at: string;
  run_id: string | null;
};
export type Metrics = {
  net_return: number;
  max_drawdown: number;
  trades: number; annual:number|null; volatility:number|null; rejects:number;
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
  coverage?:{eligible_cells:number;total_cells:number;excluded_cells:number;mature_oos:number};
  validation?:{
    costs:Record<string,{strategies:Record<string,{metrics:Metrics}>;comparable:boolean;excess:number|null;passed:boolean}>;
    adjusted_interval:{low:number;high:number};mature_decisions:number;
    operational_costs_included:boolean;annual_cost_usd?:number|null
    after_operations_return?:number|null;after_operations_excess?:number|null
    execution?:Record<string,{comparable:boolean;excess:number|null;passed:boolean}>

    evolution:{full:number;incremental:number;difference:number};
    blockers:string[];
  };
  backtest: Period;
  paper: Period;
  snapshot: {
    snapshot: string;
    schema?: number;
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
    count:number;rank_ic?:Record<string,number>;brier?:number;
  };
  forward_days: number;
  reconciled: boolean;
  interval: { low: number; high: number; excess: number };
  gate: { status: string; reason: string };
  limits: string[];
  stress: Record<string, Metrics>;
  models:(Evidence["models"][number] & {update?:{recent:number;replay:number;last_consumed:string};reload_match?: boolean; psi?:Record<string,number>})[];
  pending:number; finished:string; runtime_seconds:number;
  protocol:{version:string;target_exposure?:number;capital_usd:number;epochs:number;core:string;max_drawdown_freeze:number;gross_budget:number;weight_cap:number;max_participation_adv20:number;horizon:number;window:number};
};
export type Fill = {
  reason:string; id: string;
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
    decision:string;as_of:string;
    model: string;
    symbol: string;
    probability: number;
    expected_return: number;
    observed_return: number | null;
    ready_at: string | null;
  };
  decision?:{reason:string};raw:Detail["raw"] & {high:number;low:number};factors:Detail["factors"];
};
export type Archive = {
  available: boolean;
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
  lightgbm: "LightGBM",
  tcn: "时序网络",
  incremental: "增量候选",
};
export const states: Record<string, string> = {
  queued: "排队中",
  running: "进行中",
  failed: "失败",
  done: "已完成",
  cancelled: "已取消",
};
export type Snapshot = {
  snapshot: string;
  schema?:number; source:string;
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
    calibrated:boolean;
    boundaries: Record<string, [string, string, number]>;
  }[];
};
export type Detail = {raw:{symbol:string;open:number;close:number;volume:number}; factors:Record<string,number|string>};

export const groups = [
  { label: "", items: [["overview", "研究总览", "grid"]] },
  { label: "研究准备", items: [["data", "数据与快照", "data"], ["jobs", "实验管理", "flask"]] },
  { label: "策略验证", items: [["models", "模型评估", "model"], ["backtest", "滚动回测", "chart"], ["paper", "模拟账户", "wallet"]] },
  { label: "风控与复盘", items: [["risk", "风控与账本", "shield"], ["reports", "研究报告", "file"]] },
] as const;
export type Page = typeof groups[number]["items"][number][0];
export const pages = groups.flatMap(g => [...g.items]);
export const gates:Record<string,string> = { rejected:"未通过", quarantined:"已隔离", candidate:"候选", review_required:"待复核" };
export type Api = <T>(path: string, options?: RequestInit) => Promise<T>;
export type Phase = "backtest" | "paper";
export type Ledger = { events: Fill[]; receivable_usd?: number; cash_usd: number; frozen_reason?: string };
export type Run = { report: Report; ledger: Ledger; evidence: Evidence };
const currency = new Intl.NumberFormat("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
export const money = (x:number) => currency.format(x);
const sign = (x:number) => x > 0 ? "+" : "";
export const dollars = (x:number) => (x<0?"-":sign(x))+"$"+money(Math.abs(x));
export const pct = (x?:number|null,signed=false) => x==null ? "—" : (signed?sign(x):"") + (x*100).toFixed(2)+"%";
export const pp = (x?:number|null) => x==null ? "—" : sign(x)+(x*100).toFixed(2);
export const tone = (x?:number|null) => !x ? "" : x>0 ? "plus" : "minus";
export const costs = (m:Metrics) => m.fee_usd+m.impact_usd;
export const when = (date:string) => new Date(date).toLocaleString("zh-CN",{hour12:false});
export const limit = (r:Report) => r.protocol.max_drawdown_freeze ?? .25;
export const version = (r:Report) => r.protocol.version.replace(/^AFM-([\d.]+).*$/,"AFM $1");
export const source = (s:{source:string}) => s.source.includes("历史归档") ? "归档子集" : s.source;
export const comparable = (p:Period,key="equal") => !!p.strategies[key]?.metrics.trades;
export const excess = (p:Period,key="ensemble") => comparable(p) ?
  p.strategies[key].metrics.net_return-p.strategies.equal.metrics.net_return : null;
export function drawdowns(values:number[]) {
  let peak=0;
  return values.map(v=>{ peak=Math.max(peak,v); return peak>0 ? 1-v/peak : 0; });
}
export function segments(r:Report) {
  // Carry the preceding close into each fold so inter-fold moves are counted exactly once.
  function part(p:Period,start:number,end:number,title:string) {
    const path=(key:string)=>p.strategies[key].nav.slice(Math.max(0,start-1),end);
    const nav=path("ensemble"), gain=nav.at(-1)!-nav[0], net=gain/nav[0];
    const eq= comparable(p) ? path("equal") : null;
    const equal=eq ? eq.at(-1)!/eq[0]-1 : null;
    return { title,first:p.dates[start],last:p.dates[end-1],gain,net,equal,
      diff:equal==null?null:net-equal,dd:Math.max(...drawdowns(nav)),nav,initial:nav[0] };
  }
  const rows=[];
  for(let i=0;i<r.backtest.dates.length;i+=252){
    rows.push(part(r.backtest,i,Math.min(i+252,r.backtest.dates.length),"回测第 "+(1+i/252)+" 段"));
  }
  rows.push(part(r.paper,0,r.paper.dates.length,"独立历史模拟"));
  return rows;
}
export function gateHint(r:Report) {
  const d=r.diagnostics;
  if(r.gate.status==="rejected" && d.direction_ok===false && d.hit_rate===d.majority_accuracy && (excess(r.backtest)??0)>0 && r.backtest.strategies.ensemble.metrics.max_drawdown<limit(r))
    return "方向准确率与基线均为 "+pct(d.hit_rate)+"。";
  return r.gate.reason;
}
export function exportRun({report,evidence}:Run) {
  const url=URL.createObjectURL(new Blob([evidence.report],{type:"text/markdown;charset=utf-8"}));
  const link=document.createElement("a");
  link.download="AFQ-"+report.run_id+".md";
  link.href=url;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),2000);
}
