<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed} from 'vue'
import type {KPI,Period,Health} from './simulation-feed'
import {money,decimal,pct,tone} from './research'

const props=defineProps<{live:KPI;data?:Period;health?:Health;period:string}>()
const emit=defineEmits<{compare:[value:boolean]}>()
const a=computed(()=>props.live.attribution)
const comparison=computed(()=>props.data?.reference)
const usd=(n:number)=>n==null?'—':(n<0?'−':n>0?'+':'')+marketInfo.prefix+money(Math.abs(n)/100)
const stamp=(v?:string|number)=>v?new Date(v).toLocaleString('zh-CN',{timeZone:marketInfo.zone,hour12:false}):'—'
const stats=[['net_return','区间收益率'],['cagr','年化收益率'],['max_drawdown','最大回撤'],['sharpe','夏普比率'],['sortino','索提诺比率'],['calmar','卡玛比率'],['excess','超额收益率'],
 ['win_rate','平仓胜率'],['payoff','平均盈亏比'],['profit_factor','盈利因子'],['trades','成交笔数'],['frequency','日均成交笔数'],
 ['turnover','区间换手率'],['holding_days','平均持仓天数'],['slip_bp','加权滑点（基点）'],['cost_usd','交易成本（'+marketInfo.currency+'）'],['utilization','平均风险敞口']]
const show=(key:string,n?:number|null)=>['sharpe','sortino','calmar','payoff','profit_factor','frequency','holding_days','slip_bp','cost_usd','trades'].includes(key)?decimal(n,key==='trades'?0:2):pct(n)
const state:Record<string,string>={WAITING_FOR_BUDGET:'等待预算恢复',WAITING_FOR_RESOURCE:'等待资源',WAITING_FOR_AUTH:'等待授权',COOLING_DOWN:'冷却中',RUNNING:'执行中',PENDING:'待处理',READY:'就绪',BLOCKED:'受阻',WAITING_FOR_APPROVAL:'等待审批',EVALUATING:'评估中',CANDIDATE_READY:'待验证'}
const jobs:Record<string,string>={DEVELOP:'开发',VERIFY:'独立验证',REVIEW:'复核',EVALUATE:'评估'}
</script>
<template>
 <details class="sim-fold" @toggle="emit('compare',($event.target as HTMLDetailsElement).open)">
  <summary>回测、模拟交易与影子账户对照</summary>
  <p v-if="period==='today'">请选择日结区间，分时估值不参与跨期对照。</p>
  <template v-else-if="comparison">
   <p>模拟日结 {{comparison.start||'—'}} 至 {{comparison.end||'—'}} · {{comparison.sessions}} 个收益样本
    <span v-if="comparison.historical">　历史样本外 {{comparison.historical.start}} 至 {{comparison.historical.end}}</span></p>
   <div v-if="comparison.sessions" class="scroll"><table aria-label="绩效对照"><thead><tr>
    <th>指标</th><th>模拟账户</th><th>同源回测</th><th>{{marketInfo.benchmark}}（价格基准）</th><th v-for="(control,i) in comparison.shadows" :key="i">{{control.name}}</th>
   </tr></thead><tbody><tr v-for="[key,label] in stats" :key="key"><td>{{label}}</td>
    <td>{{show(key,comparison.paper[key])}}</td><td>{{show(key,comparison.historical?.metrics[key])}}</td>
    <td>{{show(key,comparison.market[key])}}</td><td v-for="(control,i) in comparison.shadows" :key="i">{{show(key,control.metrics[key])}}</td>
   </tr></tbody></table></div>
   <p v-for="(control,i) in comparison.shadows" :key="i">{{control.name}} · {{control.differences.length?'差异项 '+control.differences.join('、'):'已核对账户参数，仍需验证行情及风险规则一致性'}}</p>
   <small>成交及持仓统计不含前置日，换手率按双边成交金额除以区间平均净资产计算。空值表示缺少同口径证据。</small>
   <small>{{comparison.reasons.join(' · ')}}　跨期结果仅供参考，缺少严格同期受控证据时不计算模型增益。</small>
  </template>
  <p v-else>正在读取可复核的对照记录…</p>
 </details>
 <details class="sim-fold">
  <summary>收益归因　当日 <b :class="tone(a.today)">{{usd(a.today)}}</b>　累计 <b :class="tone(a.total)">{{usd(a.total)}}</b>　未归因 {{usd(a.unassigned)}}</summary>
  <div class="sim-values">
   <span>交易已实现<b :class="tone(a.realized)">{{usd(a.realized)}}</b></span><span>未实现<b :class="tone(live.metrics.unrealized)">{{usd(live.metrics.unrealized)}}</b></span>
   <span>分红确认<b>{{usd(a.dividends)}}</b></span><span>当日浮盈变化<b :class="tone(a.change)">{{usd(a.change)}}</b></span>
   <span>当日归因差额<b :class="a.day_gap?'danger':'ok'">{{usd(a.day_gap)}}</b></span>
  </div>
  <div v-if="a.rows.length" class="scroll"><table aria-label="证券收益贡献"><thead><tr>
    <th>证券</th><th>行业组</th><th>今日贡献</th><th>累计贡献</th><th>已实现</th><th>未实现</th><th>分红</th>
  </tr></thead><tbody><tr v-for="row in a.rows" :key="row.symbol">
    <td>{{row.symbol}}</td><td>{{row.sector}}</td><td :class="tone(row.today)">{{usd(row.today)}}</td>
    <td :class="tone(row.total)">{{usd(row.total)}}</td><td class="af-number">{{usd(row.realized)}}</td><td class="af-number">{{usd(row.unrealized)}}</td><td class="af-number">{{usd(row.dividends)}}</td>
  </tr></tbody></table></div>
  <div class="sim-pair"><span v-for="(n,name) in a.sectors" :key="name">{{name}} <b :class="tone(n)">{{usd(n)}}</b></span></div>
  <small>按成交净额及成本基础核算，价差、冲击及滑点不重复扣减。分红按应收确认，到账不重复确认。{{a.rotated?'存在版本切换，未将跨版本持仓归入当前模型。':'账户归因不代表模型增量收益。'}}</small>
 </details>
 <details v-if="health" class="sim-fold">
  <summary>自主任务与系统健康　{{health.scheduler?.heartbeat?health.scheduler.paused?'调度暂停':'最近心跳 '+stamp(health.scheduler.heartbeat):'暂无调度心跳'}}　待关注 {{health.tasks.filter(t=>t.status.startsWith('WAITING')||t.status==='BLOCKED').length}} 项</summary>
  <div class="sim-pair"><span>系统调度 · {{marketInfo.time}}</span><span>上次成功 {{stamp(health.last_success)}}</span><span>下次唤醒 {{stamp(health.scheduler?.next_wake)}}</span><span>采样 {{stamp(health.generated)}}</span></div>
  <p v-if="health.scheduler?.reason">{{health.scheduler.reason}}</p>
  <div class="scroll" v-if="health.tasks.length"><table aria-label="系统任务"><thead><tr><th>模块</th><th>任务</th><th>状态</th><th>原因</th><th>重试</th><th>更新时间</th><th>计划重试</th></tr></thead>
   <tbody><tr v-for="(v,i) in health.tasks" :key="i"><td>{{v.owner}}</td><td>{{jobs[v.kind]||v.kind}}</td><td :class="v.status==='BLOCKED'?'danger':v.status.startsWith('WAITING')?'warn':''">{{state[v.status]||v.status}}</td><td>{{v.reason==='BUDGET_EXHAUSTED'?'预算已用尽':v.reason||'—'}}</td><td>{{v.attempts}}</td><td>{{stamp(v.updated_at)}}</td><td>{{stamp(v.due*1000)}}</td></tr></tbody>
  </table></div>
  <p v-else>暂无待处理的自主任务。</p>
  <p v-if="health.provider">全局分析调用失败 {{health.provider.failures}} 次 · 剩余预算 {{health.provider.remaining==null?'未启用':'$'+decimal(health.provider.remaining,6)}} · 费用不计入模拟账户。</p>
  <small>系统任务与模型推理分开记录。缺少计划或推理回执时不推算执行时间。</small>
 </details>
</template>
