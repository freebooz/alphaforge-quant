import { decimal, money, pct, pp } from './research'

export const environments = {
  validation:'样本外验证', replay:'历史模拟回放', observe:'连续前瞻观察',
  rehearsal:'历史演练', forward:'独立前瞻验证', paper:'正式模拟日结'
}
export type Environment = keyof typeof environments
export const labels: Record<string,string> = {
  RESEARCH_ONLY:'仅限研究',BACKTEST_APPROVED:'可历史验证',SHADOW_APPROVED:'影子观察',
  AWAITING_APPROVAL:'待独立审批',PAPER_APPROVED:'正式模拟准入',LIMITED_PAPER:'受限模拟',
  WARNING:'退化预警',RESTRICTED:'限制新增',SUSPENDED:'暂停',REJECTED:'未准入',RETIRED:'已退役',
  INSUFFICIENT_EVIDENCE:'证据不足',INVALID_EVIDENCE:'证据异常',WATCHLIST:'观察名单',
  history:'历史研究',pending:'待日结',normal:'正常',frozen:'冻结',warning:'预警',suspended:'暂停新增',
  retiring:'退出中', running:'运行中',paused:'已暂停',queued:'排队中',
  awaiting_cost:'等待费用凭据',approved:'通过观察',rejected:'未通过',rollback:'回退',promote:'版本切换',
  EXPIRING:'准入即将到期',done:'已完成',
  research:'发起研究',failed:'研究失败',expired:'研究过期',deferred:'暂缓',observing:'配对观察',diagnostic:'历史诊断'
}
export type Value = number|null|undefined
export interface Performance {
  net?:Value; excess?:Value; sharpe?:Value; drawdown?:Value; day?:string; first?:string
  economic_net?:Value; cost?:Value; fee?:Value; impact?:Value; operating?:Value; gross?:Value; profit?:Value
  win_rate?:Value; factor?:Value; payoff?:Value; sells?:Value; trades?:Value; concentration?:Value; turnover?:Value
  erosion?:Value; current_dd?:Value; longest_loss?:Value; underwater?:Value; volatility?:Value; downside?:Value
  sortino?:Value; calmar?:Value; expectation?:Value
}
export type Observation = Performance & {
  id:string; key:string; version:string|null; name:string; env:Environment; state:string; reason:string; sessions:number
  required?:number; pending?:number; periods?:number; sealed?:boolean; stamp?:string; study?:string
  candidate?:string; pair_days?:number; backup?:string; comparison?:string; research?:boolean|null
  account?:string; fills?:number; watch?:string; failures?:number; enabled?:boolean; expires_at?:string; registry_version?:number
  events?:{day:string;event:string;version?:string;reason:string;comparison?:{gain?:number;interval?:{low:number};drawdown?:number;baseline_drawdown?:number}}[]
}
export interface Point {day:string;nav:number;benchmark:number|null;drawdown:number}
export interface Detail {
  curve:Point[]; rolling:Record<string,Performance>; metrics:Performance; prior:Performance; available:number
  error?:string; seal?:string; snapshot?:string; benchmark?:string; benchmarks?:Record<string,string>
  freeze?:number; reduce?:number; checks?:Record<string,boolean|null>; minimum?:Value; margin?:Value; lower?:Value
  interval?:{low:number;high:number}; regimes?:Record<string,{days:number;net:number}>
  sensitivity?:{name:string;net:number;excess:number;drawdown:number}[]
  correlation?:{keys:string[];values:number[][]}; attempts?:number; version?:string; reviewed?:string
  decay?:Value; comparator?:string; delta?:{net_return:Value;max_drawdown:Value;turnover:Value}
}
export interface Snapshot {
  as_of:string; period:number; environment:Environment; window:number
  evidence:{research:{stamped:string;day:string|null}|null;forward:{stamped:string;day:string|null}|null;paper:{day:string}|null}
  objects:Observation[]; selected:Observation|null; detail:Detail
  summary:{active:number; running:number; queued:number; paused:number; failed_24h:number; last_success:string|null
    approved:number; pending:number; observing:number
    alert_count:number; stages:Record<string,number>; study_count:number
    oos:{passed:number; total:number; rate:number|null; elapsed:number; failures:[string,number][]; versions:string[]}}
  tasks:{id:string; state:string; note:string; elapsed:number; changed:string; sid:string}[]
  recent_failures:{id:string; state:string; note:string; elapsed:number; changed:string; sid:string}[]
  catalog:{code:string;name:string;revision:number;id:string;enabled:boolean;stamp:string}[]
  alerts:{id:string;env:string;source_env?:Environment;state:string;reason:string;version?:string;day?:string}[]
  rules:{milestones:number[];periods:number;pair_days:number;minimum_gain:number}
}
export const usd=(v:Value)=>v==null?'—':money(v)
export const short=(id?:string|null)=>id?.slice(0,10)||'—'
export const points=(v:Value)=>v==null?'—':pp(v)+' 个百分点'
export const historical=(env:Environment)=>env==='validation'||env==='replay'
export const status=(o:Observation)=>o.watch==='WATCHLIST'&&o.state!=='SUSPENDED'?'观察名单':labels[o.state]||o.state
export const progress=(o:Observation)=>o.required?o.sessions+' / '+o.required:
  o.env==='observe'&&o.candidate?o.pair_days+' 日配对':o.sessions+' 日'
export const basis=(o:Observation)=>historical(o.env)?'全段 · 买入持有':
  o.env==='forward'?'全段 · 等权':o.env==='paper'?'近 30 日':'近 60 日 · 市场'
export function target(o:Pick<Observation,'env'|'id'|'account'>){
  const id=encodeURIComponent(o.id)
  if(historical(o.env))return '#/strategy?study='+id
  if(o.env==='observe'||o.env==='rehearsal')return '#/portfolio?book='+id
  if(o.env==='paper')return '#/account?run='+id+'&account='+encodeURIComponent(o.account||'')
  return '#/shadow?run='+id
}

export function risks(d:Detail){
  const m=d.metrics
  return [
    ['窗口当前回撤',pct(m.current_dd)],['窗口最大回撤',pct(m.drawdown)],
    ['年化波动率',pct(m.volatility)],['下行波动率',pct(m.downside)],
    ['Sortino',decimal(m.sortino,2)],['Calmar',decimal(m.calmar,2)],
    ['最长连亏天数',m.longest_loss],['最长未创新高天数',m.underwater],
    ['降仓线',pct(d.reduce)],['冻结线',pct(d.freeze)],
    ['距冻结线',d.freeze!=null&&m.current_dd!=null?points(d.freeze-m.current_dd):'—']
  ]
}

export function costs(m:Performance){
  return [
    ['毛利润',usd(m.gross)],['佣金',usd(m.fee)],['价差及冲击',usd(m.impact)],
    ['交易成本合计',usd(m.cost)],['交易净利润',usd(m.profit)],['增量运营费',usd(m.operating)],
    ['完全成本净利润',m.profit!=null&&m.operating!=null?usd(m.profit-m.operating):'待核验'],
    ['交易成本侵蚀率',pct(m.erosion)],['换手率',pct(m.turnover)],['成交笔数',m.trades],
    ['平均每笔交易成本',m.trades&&m.cost!=null?usd(m.cost/m.trades):'—'],['胜率',pct(m.win_rate)],
    ['平均盈亏比',decimal(m.payoff,2)],['盈利因子',decimal(m.factor,2)],
    ['前三笔正收益占比',pct(m.concentration)],['每笔卖出期望',usd(m.expectation)]
  ]
}
