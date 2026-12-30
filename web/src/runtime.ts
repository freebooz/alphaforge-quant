import type { Page } from './research'

export const destinations: Record<string, Page> = {
  data:'sources', factor:'factors', training:'jobs', strategy:'strategy',
  backtest:'backtest', profit:'profit', simulation:'account', evolution:'resources',
}
export const needs:Record<string, string> = {
  data:'数据源授权、可用存储与采集额度',
  factor:'已登记快照、可用样本与因子研究方案',
  training:'训练快照、训练参数与工作进程',
  strategy:'逐日成分快照、封存研究及有效数据授权。前瞻观察还需要自动日线计划',
  backtest:'历史数据快照与冻结的策略配置',
  profit:'已完成回测与完整的验证证据',
  simulation:'模拟账户、行情覆盖与账本对账',
  evolution:'调度器心跳、执行器权限与资源预算'
}
export const presets:Record<string,string> = {all:'全面自主运行',research:'投研训练',monitor:'交易监控',custom:'自定义'}
export const tradeNames = {OFF:'交易锁定',FROZEN:'全局已冻结',REDUCE_ONLY:'仅减仓',PAPER_ENABLED:'模拟交易已开启'}
export const stateNames = {RUNNING:'系统运行中',STOPPED:'系统已停止',PAUSED:'系统已暂停',DRAINING:'任务收尾中'}
export type Center = {
  key:string; name:string; enabled:boolean; permitted:boolean; state:string; native:boolean|null
  running:number; waiting:number; task:string; note:string; progress:number|null; stamp:string
  start:number; end:number; priority:number; failed:boolean
}
type Account = {id:string;created?:string;name:string;mode:string;status:string;strategy:string;model:string;positions:number|null;orders:number|null}
export type Trading = {
  mode:keyof typeof tradeNames; account:string; version:number; accounts:Account[]
  external:number; stop:{version:number; frozen:boolean; reason:string}; changed:string
}
export type BusinessFlow = {
  stages: {key:string;name:string;page:string;value:string;detail:string;status:'fault'|'ok'|'waiting'|'paused'|'running'}[]
  blocked:number; faults:number; target:string; updated:string|null; next_collection:string|null
  continuous_seconds:number|null; health_samples:number|null
}
export type Runtime = {
  pipeline?: BusinessFlow
  state:keyof typeof stateNames; trading:Trading; version:number; centers:Center[]; preset:string; observed:string
  resources:{memory_mb:number|null;free_bytes:number|null;gpu_name:string|null;training_concurrency:number}
  records:{at_utc:string;action:string;job_id:string;note:string}[]
}
export const attention=(c:Center)=>c.failed || c.state.endsWith('离线') || ['原调度已停','未配置计划','等待数据','等待条件'].includes(c.state)
export const windowText=(c:Center)=> c.start===0 && c.end===24?'全天':String(c.start).padStart(2,'0')+':00 – '+String(c.end).padStart(2,'0')+':00'
export const sharedWorker=(c:Center)=>['factor','training','strategy','backtest','profit'].includes(c.key)
