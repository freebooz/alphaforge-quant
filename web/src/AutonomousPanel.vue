<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {onKpi} from "./workspaceActivity"
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import Drawer from './Drawer.vue'
import InvestmentGoals from './InvestmentGoals.vue'
import Grid from './ProfitTable.vue'
import { type Api, money, pct, when } from './research'

type Stamp = string | null
type Amount = number | null
type Task = {
  id: string; iteration_id: string; owner: string; priority: string; status: string
  objective: string; attempts: number; reason: string | null; updated_at: Stamp
}
type Agent = {
  agent_id: string; status: string; task_id: string | null; session_id: string | null
  workspace: string | null; heartbeat: Stamp; started_at: Stamp; ended_at?: Stamp; iteration_id: string | null
  steps: unknown; context_bytes: Amount; reason: string | null
}
type Evaluation = {
  current_level: string; target_level: string; goal_achieved: boolean
  evaluation_time: Stamp; evaluated_version: string; recommended_action: string; next_trigger: unknown
  engineering: {
    score: Amount; evidence_coverage: Amount; test_pass_rate: Amount; critical_test_pass_rate?: Amount; status: string
    items: { id: string; name: string; group: string; weight: number; status: string; evidence: string | null }[]
  }
  observations?: {
    accounts: {
      account: string; mode: string; model: string; version: string; strategy: string
      status: string; cash_cents: Amount; pnl_cents: Amount; fills: number; linked_fills: number; rejected: number
    }[]
    strategies: { code: string; revision: number }[]
    profit_watch: { run_id: string; day: string; state: string }[]
    forward_cohorts: { run_id: string; version: string; days: number; start: string; end: string }[]
  }
  dual_agent: Record<string, boolean | null>
  autonomous_operation: { status: string; calendar_days: Amount; trading_days: Amount; manual_interventions: Amount; duplicate_orders: Amount; accounting_errors: Amount }
  investment_capability: {
    forward_trading_days: Amount; completed_predictions: Amount; completed_trades: Amount
    net_return: Amount; benchmark_return: Amount; excess_return: Amount; maximum_drawdown: Amount
    sharpe_ratio: Amount; statistical_evidence: string; status: string
  }
  self_evolution: {
    completed_experiments: Amount; accepted_candidates: Amount; rejected_candidates: Amount
    rollback_verified: boolean; forward_improvement_verified: boolean; status: string
  }
  veto_issues: unknown[]; critical_issues: unknown[]; missing_capabilities: unknown[]
  regressions: unknown[]; invalid_evidence: unknown[]; pending_validation: unknown[]; optimization_tasks: unknown[]
}
type Snapshot = {
  scheduler: { state: string; heartbeat: Stamp; next_wake: Stamp; reason: string | null; version: string }
  agents: Agent[]; tasks: Task[]; evaluation: Evaluation | null
  events: { id: string; kind: string; created_at: Stamp; detail: unknown }[]
  evidence: { id: string; kind: string; digest: string; created_at: Stamp; task_id: string | null }[]
  releases: { id: string; status: string; digest: string; created_at: Stamp; reason: string | null }[]
  models: { id: string; status: string; kind: string; created_at: Stamp }[]
  budget: {
    account: string; daily_runs: Amount; max_runs: Amount; daily_tokens: Amount; monthly_tokens: Amount
    reserved_usd: Amount; confirmed_usd: Amount; remaining_usd: Amount
  }[]
  budget_history?: { day: string; account: string; runs: Amount; tokens: Amount; confirmed_usd: Amount }[]
  resources: { cpu_percent: Amount; gpu_percent: Amount; memory_free_mb: Amount; disk_free_mb: Amount }
}

const props = defineProps<{ api: Api; editable: boolean; role?:string }>()
const labels: Record<string, string> = {
  AGENT_A: 'Agent A · 开发', AGENT_B: 'Agent B · 独立评估', INVESTMENT_AI: '投资分析 AI',
  PENDING: '待处理', READY: '就绪', CLAIMED: '已领取', RUNNING: '运行中', CHECKPOINTED: '已保存进度',
  WAITING_FOR_DATA: '等待数据', WAITING_FOR_DEPENDENCY: '等待依赖', WAITING_FOR_BUDGET: '等待预算',
  WAITING_FOR_AUTH: '等待认证', WAITING_FOR_RESOURCE: '等待资源', WAITING_FOR_APPROVAL: '等待审批',
  CANDIDATE_READY: '候选已就绪', EVALUATING: '评估中', REJECTED: '已拒绝', REWORK_REQUIRED: '需返工',
  APPROVED: '已准入', RELEASING: '发布中', RELEASED: '已发布', COOLING_DOWN: '冷却中', FAILED: '失败',
  BLOCKED: '已阻塞', CANCELLED: '已取消', COMPLETED: '已完成', IDLE: '空闲', PAUSED: '已暂停',
  OFFLINE: '离线', STOPPED: '已停止', DISABLED: '未启用', UNASSESSED: '未评估', PASSED: '通过',
  INSUFFICIENT: '证据不足', WAITING_FOR_MARKET_DATA: '等待新增市场数据', AUTOMATION_INCOMPLETE: '自动化验证未完成',
  AUTHENTICATION_REQUIRED: '需要认证', AUTHENTICATION_EXPIRED: '认证已过期', EXECUTOR_UNAVAILABLE: '执行器不可用',
  BUDGET_EXHAUSTED: '预算耗尽', BUDGET_RECOVERED: '运行额度已恢复', ROLLED_BACK: '已回退', GOAL_ACHIEVED: '目标已达成',
  NEW_MARKET_DATA: '新增市场数据', TRADING_DAY_CLOSED: '交易日收盘', BASELINE_EVALUATION: '基线评估',
  STABLE_OPERATION_AND_CONTINUOUS_MONITORING: '稳定运行与持续监测', CONTINUE_DEVELOPMENT: '继续开发',
  INVALID_EVIDENCE: '证据无效', SAFETY_BLOCKED: '安全限制', RISK_CONTROL_FAILED: '风控未通过',
  CONTINUE_OPERATION_VALIDATION: '继续验证连续运行', CONTINUE_EVOLUTION_VALIDATION: '继续验证自主进化',
  INSUFFICIENT_EVIDENCE: '证据不足', RESEARCH_REQUIRED: '需进一步研究', SUFFICIENT: '证据充分',
  manual: '手动模拟', auto: '自主模拟', assisted: 'AI 辅助', shadow: '影子模拟', replay: '历史回放',
  NORMAL: '运行中', EMERGENCY_STOP: '紧急停止', REDUCE_ONLY: '仅减仓', RESTRICTED: '限制新增',
  ARCHIVED: '已归档', RECONCILING: '待对账',
  SYSTEM_STARTED: '系统启动', SCHEDULER_RECOVERED: '调度器恢复', AUTOMATIC_WAKEUP: '自动唤醒',
  EVALUATION_REQUIRED: '需要验收', EVALUATION_FAILED: '验收失败', DUPLICATE_BLOCKED: '重复任务拦截',
  DIRECTION_BLOCKED: '优化方向已暂停', ROLLBACK_BLOCKED: '回退受阻', ROLLBACK: '版本回退',
  RESULT: '执行结果', GATE: '准入检查', INCIDENT: '异常记录', EVALUATION: '独立评估',
  NETWORK_UNAVAILABLE: '网络不可用', RESOURCE_LIMIT: '可用资源不足', RATE_LIMITED: '暂时限流',
  MODEL_UNAVAILABLE: '模型不可用', QUOTA_EXHAUSTED: '额度用尽', PERMISSION_BLOCKED: '权限受限',
  STALE_BASELINE: '基线已变化', INDEPENDENT_CHECK_FAILED: '独立验证未通过', LEASE_EXPIRED: '租约过期',
  DUPLICATE_CANDIDATE: '候选版本重复', DEFECT_CONFIRMED: '缺陷已复现',
}
const checks: Record<string, string> = {
  agent_a_execution_verified: '开发进程', agent_b_execution_verified: '评估进程',
  automatic_wakeup_verified: '自动唤醒', task_handover_verified: '无人交接', context_recovery_verified: '上下文恢复',
  permission_isolation_verified: '权限隔离', anti_cheating_verified: '防作弊', budget_control_verified: '预算控制',
  session_isolation_verified: '会话隔离', duplicate_prevention_verified: '重复拦截',
}
const agentFields: Record<string, string> = {
  agent_id: '执行身份', status: '状态', task_id: '任务编号', session_id: '会话编号',
  workspace: '工作区', heartbeat: '最近心跳', started_at: '开始时间', iteration_id: '迭代编号',
  steps: '已完成步骤', context_bytes: '上下文（字节）', reason: '说明',
  ended_at: '结束时间', pid: '进程编号', model: '模型', diagnostic: '诊断', id: '执行编号',
}
const tabs = ['迭代队列', '目标验收', '验收证据', '版本与进化', '费用与资源', '调度事件']
const state = ref<Snapshot>(), tab = ref(tabs[0]), status = ref('')
const loading = ref(false), busy = ref(false), error = ref(''), controlError = ref(''), message = ref('')
const detail = ref<{ title: string; data: unknown; agent?: boolean }>(), evidenceLoading = ref(''), evidenceError = ref('')
const now = ref(Date.now())
const report = computed(() => state.value?.evaluation)
const inv = computed(() => report.value?.investment_capability)
const observations = computed(() => report.value?.observations)
const ops = computed(() => report.value?.autonomous_operation)
const evolution = computed(() => report.value?.self_evolution)
const taskStates = computed(() => [...new Set(state.value?.tasks.map(t => t.status))])
const visibleTasks = computed(() => state.value?.tasks.filter(t => !status.value || status.value === t.status) ?? [])
const stoppable = (t: Task) => t.owner === 'AGENT_A' && !['APPROVED','RELEASING','RELEASED','REJECTED','CANDIDATE_READY','COMPLETED','CANCELLED','FAILED'].includes(t.status)
const findings = computed(() => {
  const r = report.value
  return r ? [
    ['一票否决', r.veto_issues], ['关键问题', r.critical_issues], ['能力缺口', r.missing_capabilities],
    ['能力退化', r.regressions], ['无效证据', r.invalid_evidence], ['待验证', r.pending_validation], ['改进任务', r.optimization_tasks],
  ] as const : []
})
const label = (s?: string | null) => s ? labels[s] ?? s : '—'
const statusTone=(s?:string)=>!s||['UNASSESSED','PENDING'].includes(s)?'unknown':
  ['FAILED','INVALID_EVIDENCE','SAFETY_BLOCKED','RISK_CONTROL_FAILED'].includes(s)?'critical':
  ['PASSED','GOAL_ACHIEVED'].includes(s)?'healthy':'caution'
const verdict = (s?: string) => s === 'PENDING' ? '待验证' : label(s)
const time = (s: Stamp) => s && Number.isFinite(Date.parse(s)) ? when(s) : '—'
const value = (x: unknown) => x == null || x === '' ? '—' : typeof x === 'object' ? JSON.stringify(x) : String(x)
const trigger = (x: unknown) => typeof x === 'string' ? label(x) : value(x)
const verified = (x?: boolean | null) => x === true ? '已验证' : '未证实'
const usage = (x: Amount) => x == null ? '—' : x + '%'
const usd = (x: Amount) => x == null ? '未知' : String(x)
const cents = (x: Amount) => x == null ? '—' : money(x / 100)
function elapsed(a: Agent) {
  if (!a.started_at) return '—'
  const end = ['RUNNING','EVALUATING','CLAIMED'].includes(a.status) ? now.value : Date.parse(a.ended_at || '')
  const sec = Math.floor((end - Date.parse(a.started_at)) / 1000)
  return sec >= 0 ? Math.floor(sec / 60) + ' 分 ' + sec % 60 + ' 秒' : '—'
}

let request = 0
async function refresh() {
  const sequence = ++request
  loading.value = true
  try {
    const snapshot = await props.api<Snapshot>('autonomous')
    if (request !== sequence) return
    state.value = snapshot
    if (!taskStates.value.includes(status.value)) status.value = ''
    now.value = Date.now()
    error.value = ''
  } catch (e) {
    if (request === sequence) error.value = '读取调度状态失败，已显示的数据可能过期。' + String(e)
  } finally {
    if (request === sequence) loading.value = false
  }
}
async function control(action: string, task_id?: string) {
  if (!props.editable || busy.value || error.value) return
  if (action === 'cancel' && !confirm('确认停止开发任务 ' + task_id + '？')) return
  if (action === 'rollback' && !confirm('确认申请恢复上一稳定版本？请先核对发布记录。')) return
  busy.value = true
  controlError.value = message.value = ''
  try {
    const result = await props.api<{message: string}>('autonomous/control', {
      method: 'POST', body: JSON.stringify({action, task_id}),
    })
    message.value = result.message
    await refresh()
  } catch (e) {
    controlError.value = String(e)
  } finally {
    busy.value = false
  }
}
async function showEvidence(id: string) {
  if (evidenceLoading.value) return
  evidenceLoading.value = id
  evidenceError.value = ''
  try {
    const data = await props.api('autonomous/evidence/' + encodeURIComponent(id))
    detail.value = {title: '验收证据详情', data}
  } catch (e) {
    evidenceError.value = String(e)
  } finally {
    evidenceLoading.value = ''
  }
}
onMounted(() => {
  refresh()

})
onBeforeUnmount(() => { request++ })
onKpi(['evolution'],()=>{if(!busy.value&&!loading.value)return refresh()})
</script>

<template>
  <section class="card autonomous" aria-label="双 Agent 自主迭代">
    <div class="top">
      <h2>双 Agent 自主迭代</h2>
      <div class="row">
        <span v-if="state" class="badge">调度器 · {{ label(state.scheduler.state) }}</span>
        <button class="plain" :disabled="loading || busy" @click="refresh">刷新状态</button>
      </div>
    </div>
    <p v-if="error || controlError" role="alert" class="alert">{{ error || controlError }}</p>
    <p v-else-if="message" role="status" class="notice">{{ message }}</p>
    <p v-else-if="!state" role="status">正在读取调度器和任务状态…</p>
    <InvestmentGoals :api="api" :role="role"/>
    <template v-if="state">
      <div class="facts">
        <span>能力等级<b>{{ label(report?.current_level) }} / {{ report?.target_level ?? 'L5' }}</b></span>
        <span>工程得分<b>{{ report?.engineering.score ?? '—' }} / 100</b></span>
        <span>证据覆盖率<b>{{ pct(report?.engineering.evidence_coverage) }}</b></span>
        <span>真实前瞻交易日<b>{{ inv?.forward_trading_days ?? '—' }}</b></span>
        <span>自主运行<b :data-emphasis="statusTone(ops?.status)">{{ verdict(ops?.status) }}</b></span>
        <span>投资验证<b :data-emphasis="statusTone(inv?.status)">{{ verdict(inv?.status) }}</b></span>
        <span>自主进化<b :data-emphasis="statusTone(evolution?.status)">{{ verdict(evolution?.status) }}</b></span>
      </div>
      <p>版本 {{ state.scheduler.version || '—' }}　最近心跳 {{ time(state.scheduler.heartbeat) }}　下次调度 {{ time(state.scheduler.next_wake) }}</p>
      <p v-if="state.scheduler.reason" class="notice">{{ state.scheduler.reason }}</p>
      <div class="row">
        <fieldset v-if="editable" class="row controls" :disabled="busy || !!error" aria-label="双 Agent 调度操作">
          <button v-if="state.scheduler.state === 'PAUSED'" @click="control('resume')">恢复迭代</button>
          <button v-else-if="['STOPPED','DISABLED','OFFLINE','NOT_STARTED'].includes(state.scheduler.state)" @click="control('start')">启动迭代</button>
          <button v-else class="plain" @click="control('pause')">暂停迭代</button>
          <button @click="control('evaluate')">立即评估</button>
          <button class="plain" @click="control('health')">健康检查</button>
        </fieldset>
        <a class="link" href="#/runtime?tab=accounts">账户监控</a>
        <a class="link" href="#/runtime?tab=risk">风险控制</a>
      </div>
      <div class="agent-pair">
        <article v-for="a in state.agents" :key="a.agent_id">
          <div class="top">
            <strong>{{ label(a.agent_id) }}</strong>
            <span class="badge">{{ label(a.status) }}</span>
          </div>
          <p v-if="a.reason">{{ label(a.reason) }}</p>
          <p>任务 {{ a.task_id || '—' }}　迭代 {{ a.iteration_id || '—' }}</p>
          <div class="top">
            <small>心跳 {{ time(a.heartbeat) }}　耗时 {{ elapsed(a) }}</small>
            <button class="link" @click="detail = {title: label(a.agent_id), data: a, agent: true}">执行详情</button>
          </div>
        </article>
      </div>
      <div class="row tabs" aria-label="迭代管理">
        <button v-for="t in tabs" :key="t" :aria-pressed="tab === t" @click="tab=t">{{ t }}</button>
      </div>

      <template v-if="tab === '迭代队列'">
        <div class="top">
          <h3>任务记录 · {{ visibleTasks.length }}</h3>
          <select v-model="status" aria-label="任务状态">
            <option value="">全部状态</option>
            <option v-for="s in taskStates" :key="s" :value="s">{{ label(s) }}</option>
          </select>
        </div>
        <div v-if="visibleTasks.length" class="scroll" tabindex="0">
          <table aria-label="迭代任务">
            <thead><tr><th>优先级</th><th>任务目标</th><th>状态</th><th>操作</th><th>负责人</th><th>原因</th><th>尝试次数</th><th>更新时间</th><th>迭代编号</th><th>任务编号</th></tr></thead>
            <tbody><tr v-for="task in visibleTasks" :key="task.id">
              <td>{{ task.priority }}</td>
              <td><span class="truncate" :title="task.objective" tabindex="0">{{ task.objective }}</span></td>
              <td>{{ label(task.status) }}</td>
              <td><button class="plain" @click="detail = {title:'迭代任务详情',data:task}">详情</button>
                <button v-if="editable && stoppable(task)" class="plain" :disabled="busy || !!error" @click="control('cancel',task.id)">停止任务</button></td>
              <td>{{ label(task.owner) }}</td>
              <td><span class="truncate" :title="task.reason || undefined" tabindex="0">{{ label(task.reason) }}</span></td>
              <td>{{ task.attempts }}</td><td>{{ time(task.updated_at) }}</td><td>{{ task.iteration_id }}</td><td>{{ task.id }}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-else>队列中暂无任务。</p>
      </template>

      <template v-else-if="tab === '目标验收'">
        <template v-if="report && inv && ops">
          <div class="top">
            <h3>{{ report.goal_achieved ? '目标已达成' : '目标尚未达成' }} · {{ time(report.evaluation_time) }}</h3>
            <button class="link" @click="detail={title:'完整评估结果',data:report}">完整评估结果</button>
          </div>
          <p>受评版本 {{ report.evaluated_version || '—' }}　下一步 {{ label(report.recommended_action) }}　唤醒条件 {{ trigger(report.next_trigger) }}</p>
          <details v-for="[title,items] in findings" :key="title" :open="title === '一票否决' && !!items?.length" v-show="items?.length">
            <summary>{{ title }} · {{ items?.length }}</summary>
            <ul><li v-for="(item,i) in items" :key="i">{{ value(item) }}</li></ul>
          </details>
          <h3>模拟投资与连续运行</h3>
          <Grid :headers="['预测完成','模拟成交','净收益率','基准收益率','超额收益率','最大回撤','夏普比率','统计证据']"
            :rows="[[inv.completed_predictions,inv.completed_trades,pct(inv.net_return),pct(inv.benchmark_return),pct(inv.excess_return),pct(inv.maximum_drawdown),inv.sharpe_ratio,label(inv.statistical_evidence)]]"/>
          <Grid :headers="['自然日','交易日','人工干预','重复订单','账务错误']"
            :rows="[[ops.calendar_days,ops.trading_days,ops.manual_interventions,ops.duplicate_orders,ops.accounting_errors]]"/>
          <template v-if="observations?.accounts?.length">
            <h3>账户独立复算 · {{marketInfo.currency}}</h3>
            <Grid :headers="['账户','模式','状态','现金','账面盈亏','成交','关联预测成交','拒绝委托','模型','版本','策略']"
              :rows="observations.accounts.map(a=>[a.account,label(a.mode),label(a.status),cents(a.cash_cents),cents(a.pnl_cents),a.fills,a.linked_fills,a.rejected,a.model,a.version,a.strategy])"/>
          </template>
          <template v-if="report.engineering.items?.length">
            <h3>工程验收 · 已验证项通过率 {{ pct(report.engineering.test_pass_rate) }} · 全部必验项通过率 {{ pct(report.engineering.critical_test_pass_rate??null) }}</h3>
            <Grid :headers="['能力','验收项','权重','结论','证据或失败原因']"
              :rows="report.engineering.items.map(i=>[i.group,i.name,i.weight,verdict(i.status),i.evidence])"/>
          </template>
          <h3>双 Agent 运行证据</h3>
          <Grid :headers="['核验项','核验状态']" :rows="Object.entries(report.dual_agent).map(([k,v])=>[checks[k] ?? k,verified(v)])"/>
        </template>
        <p v-else>暂无独立评估记录。</p>
      </template>

      <template v-else-if="tab === '验收证据'">
        <p v-if="evidenceError" class="alert" role="alert">{{ evidenceError }}</p>
        <div v-if="state.evidence.length" class="scroll" tabindex="0">
          <table aria-label="验收证据">
            <thead><tr><th>时间</th><th>证据类型</th><th>操作</th><th>任务编号</th><th>内容摘要</th><th>证据编号</th></tr></thead>
            <tbody><tr v-for="row in state.evidence" :key="row.id">
              <td>{{ time(row.created_at) }}</td><td>{{ label(row.kind) }}</td>
              <td><button class="plain" :disabled="!!evidenceLoading" @click="showEvidence(row.id)">{{ evidenceLoading === row.id ? '读取中' : '查看证据' }}</button></td>
              <td>{{ row.task_id || '—' }}</td><td>{{ row.digest }}</td><td>{{ row.id }}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-else>暂无验收证据。</p>
      </template>

      <template v-else-if="tab === '版本与进化'">
        <div class="top">
          <h3>候选版本与发布历史</h3>
          <button v-if="editable" class="plain" :disabled="busy || !!error || !state.releases.some(r=>r.status==='RELEASED')" @click="control('rollback')">恢复上一稳定版本</button>
        </div>
        <Grid :headers="['时间','状态','原因','发布编号','产物摘要']" :rows="state.releases.map(r=>[time(r.created_at),label(r.status),r.reason,r.id,r.digest])"/>
        <h3>模型与策略</h3>
        <div v-if="evolution" class="facts">
          <span>已完成实验<b>{{ evolution.completed_experiments ?? '—' }}</b></span>
          <span>已准入候选<b>{{ evolution.accepted_candidates ?? '—' }}</b></span>
          <span>已拒绝候选<b>{{ evolution.rejected_candidates ?? '—' }}</b></span>
          <span>版本回退<b>{{ verified(evolution.rollback_verified) }}</b></span>
          <span>前瞻改善<b>{{ verified(evolution.forward_improvement_verified) }}</b></span>
        </div>
        <Grid :headers="['类型','版本','状态','创建时间']" :rows="state.models.map(m=>[label(m.kind),m.id,label(m.status),time(m.created_at)])"/>
        <Grid v-if="observations?.strategies?.length" :headers="['策略代码','最新修订号']"
          :rows="observations.strategies.map(s=>[s.code,s.revision])"/>
        <Grid v-if="observations?.forward_cohorts?.length" :headers="['模型','版本','前瞻交易日','开始日期','结束日期']"
          :rows="observations.forward_cohorts.map(c=>[c.run_id,c.version,c.days,c.start,c.end])"/>
        <Grid v-if="observations?.profit_watch?.length" :headers="['日期','模型','盈利监测状态']"
          :rows="observations.profit_watch.map(w=>[w.day,w.run_id,label(w.state)])"/>
        <div class="row"><a class="link" href="#/models">模型版本</a><a class="link" href="#/factors">因子研究</a><a class="link" href="#/strategy">策略对比</a><a class="link" href="#/profit">收益与风险验证</a></div>
      </template>

      <template v-else-if="tab === '费用与资源'">
        <div class="facts">
          <span>CPU 使用率<b>{{ usage(state.resources.cpu_percent) }}</b></span>
          <span>GPU 使用率<b>{{ usage(state.resources.gpu_percent) }}</b></span>
          <span>可用内存 / MiB<b>{{ state.resources.memory_free_mb ?? '—' }}</b></span>
          <span>可用磁盘 / MiB<b>{{ state.resources.disk_free_mb ?? '—' }}</b></span>
        </div>
        <h3>调用与费用 · USD · 按 UTC 统计</h3>
        <Grid :headers="['账户','今日运行次数','每日次数上限','今日 Token','本月 Token','今日确认费用','已预留费用','全局剩余预算']"
          :rows="state.budget.map(b=>[label(b.account),b.daily_runs,b.account==='AGENT_B'&&b.max_runs===null?'不限次数':b.max_runs,b.daily_tokens,b.monthly_tokens,usd(b.confirmed_usd),usd(b.reserved_usd),usd(b.remaining_usd)])"/>
        <template v-if="state.budget_history?.length">
          <h3>每日用量 · UTC</h3>
          <Grid :headers="['日期','账户','调用次数','Token','已确认费用 / USD']"
            :rows="state.budget_history.map(h=>[h.day,label(h.account),h.runs,h.tokens,usd(h.confirmed_usd)])"/>
        </template>
      </template>

      <template v-else>
        <Grid :headers="['时间','事件','详情','事件编号']" :rows="state.events.map(e=>[time(e.created_at),label(e.kind),value(e.detail),e.id])"/>
      </template>
    </template>
    <Drawer v-if="detail" :title="detail.title" @close="detail=undefined">
      <template v-if="detail.agent && detail.data && typeof detail.data === 'object'">
        <Grid :headers="['执行信息','当前值']" :rows="Object.entries(detail.data).map(([k,v])=>[agentFields[k] ?? k,value(v)])"/>
      </template>
      <pre v-else>{{ JSON.stringify(detail.data,null,2) }}</pre>
    </Drawer>
  </section>
</template>

<style scoped>
.agent-pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr));gap:12px;margin:16px 0}
article{min-width:0;padding:12px 14px;background:var(--panel);border-radius:8px}
.controls{border:none;padding:0;min-width:0}
.autonomous .scroll,.autonomous .tabs{margin:12px 0}
td button+button{margin-left:6px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.6}
details{padding:5px 0}
</style>
