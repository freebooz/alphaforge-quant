<script setup lang="ts">
import { useNumber } from "./display"
const numberOf = useNumber()
import {computed,ref,watch} from 'vue'
import {changes} from './workspaceActivity'
import EquityChart from './EquityChart.vue'
import Icon from './Icon.vue'
import {type Account,type Api,type Report,type Workbench,type GlobalRisk,pct,pp,excess,limit,version,stages} from './research'
const props=defineProps<{api:Api;report:Report;bench:Workbench;risk?:GlobalRisk}>()
const account=ref<Account>()
const issue=ref('')
let generation=0
watch([()=>props.bench,()=>props.report.run_id,changes('simulation','model_quality')],async()=>{
  const seq=++generation
  try{
    const data=await props.api<Account>('paper/'+props.report.run_id+'/forward')
    if(seq===generation){account.value=data;issue.value=''}
  }catch(e){if(seq===generation){issue.value=String(e);account.value=undefined}}
},{immediate:true})
const r=computed(()=>props.report)
const strategy=computed(()=>r.value.backtest.strategies.ensemble)
const perf=computed(()=>strategy.value.metrics)
const diff=computed(()=>excess(r.value.backtest))
const days=computed(()=>account.value?.initialized?account.value.qualified_days:account.value?0:null)
const stage=computed(()=>props.bench.registry.find(a=>a.run_id===r.value.run_id)?.state)
const stateLabel=computed(()=>stage.value?stages[stage.value]||stage.value:'未登记 · 历史只读')
const shadow=computed(()=> (days.value??'—')+' / '+props.bench.required_days)
const frozen=computed(()=>!!(props.risk?.frozen||account.value?.frozen_reason))
const spark=computed(()=>{
  const nav=strategy.value.nav,min=Math.min(...nav),span=Math.max(...nav)-min||1
  return Array.from({length:80},(_,i)=>i+','+(34-32*(nav[Math.round((nav.length-1)*i/79)]-min)/span).toFixed(1)).join(' ')
})
const checks=computed(()=>{
  const d=r.value.diagnostics,eq=r.value.backtest.strategies.equal,low=r.value.interval.low
  return [
    ['方向预测',d.direction_ok==null?'旧版未记录':d.direction_ok?'已通过':'未超过基线',d.direction_ok?'mint':'coral'],
    ['同池等权成交',eq.frozen?'已冻结':eq.metrics.trades+' 笔',!eq.frozen&&eq.metrics.trades?'mint':'coral'],
    ['回撤低于 '+pct(limit(r.value)).replace('.00%','%'),pct(perf.value.max_drawdown),perf.value.max_drawdown<limit(r.value)?'mint':'coral'],
    ['95% 区间下界',diff.value==null?'不可比较':pp(low)+' 个百分点',diff.value!=null&&low>0?'mint':'coral'],
    ['合格影子日',shadow.value+' 日',(days.value??0)>=props.bench.required_days?'mint':'amber']
  ]
})
const alerts=computed(()=>{
  const a=[],d=r.value.diagnostics
  if(frozen.value)a.push(['risk','模拟账户受限',props.risk?.reason||account.value?.frozen_reason||'检查冻结原因','风控'])
  if(strategy.value.frozen)a.push(['backtest','回测触发冻结','最大回撤 '+pct(perf.value.max_drawdown)+' · 冻结线 '+pct(limit(r.value)),'复盘'])
  if(stage.value!=='paper')a.push(['admission','策略'+stateLabel.value,'核对准入条件与复核记录','复核'])
  if(d.direction_ok===false)a.push(['forecast','方向预测未通过','方向准确率 '+pct(d.hit_rate)+' · 基线 '+pct(d.majority_accuracy),'核验'])
  if(issue.value)a.push(['account','账户状态暂不可用','检查持续模拟账户','重试'])
  else if(days.value!=null&&days.value<props.bench.required_days)a.push(['shadow','影子观察未达标','连续合格观察 '+shadow.value+' 日','进度'])
  return a
})
</script>
<template>
<div class="dash" data-testid="research-dashboard">
 <div class="tiles">
  <a href="#/backtest"><span>样本外净收益</span><b :class="perf.net_return<0?'coral':'ice'">{{pct(perf.net_return,true)}}</b><small>{{r.backtest.dates.length}} 日 · 交易成本后</small>
    <svg class="spark" viewBox="0 0 80 36" aria-hidden="true"><polyline pathLength="1" :points="spark" fill="none" stroke="currentColor" stroke-width="1.6"/></svg></a>
  <a href="#/profit"><Icon name="chart"/><span>同池净超额</span><b class="ocean">{{pp(diff)}}<em v-if="diff!=null">个百分点</em></b><small>{{diff==null?'冻结或无成交 · 不可比较':'等权组合 '+pct(r.backtest.strategies.equal.metrics.net_return,true)}}</small></a>
  <a href="#/risk"><Icon name="shield"/><span>最大回撤</span><b class="coral">{{pct(perf.max_drawdown)}}</b><small>冻结线 {{pct(limit(r))}}{{strategy.frozen?' · 回测已冻结':''}}</small></a>
  <a href="#/shadow"><Icon name="clock"/><span>合格影子日</span><b class="amber">{{shadow}}<em>日</em></b><small>{{issue?'账户暂不可用':!account?'核对中…':account.initialized?'连续合格前瞻交易日':'尚未初始化观察账户'}}</small></a>
 </div>
 <div class="dash-columns">
  <EquityChart :period="r.backtest" more/>
  <section class="card screening">
    <div class="top"><h2>策略准入</h2><a href="#/admission" class="flag" :class="stage==='paper'?'mint':'coral'">{{stateLabel}}</a></div>
    <div class="check-row" v-for="[label,val,color] in checks" :key="label">
      <Icon :class="color" :name="color==='mint'?'check':color==='amber'?'clock':'warn'"/>{{label}}<b :class="color">{{val}}</b>
    </div>
    <a class="gate-reason" href="#/profit"><Icon name="warn"/>{{r.gate.reason}}</a>
  </section>
 </div>
 <div class="dash-columns">
  <section class="card areas">
    <div class="top"><h2>研究与模拟分区</h2><small>{{version(r)}} / {{numberOf(r.run_id)}}</small></div>
    <div class="scroll" tabindex="0"><table><thead><tr><th>环境</th><th>窗口</th><th>净收益</th><th>基准状态</th><th>执行状态</th><th>详情</th></tr></thead>
    <tbody>
    <tr v-for="phase in (['backtest','paper'] as const)" :key="phase">
      <td>{{phase==='backtest'?'滚动样本外':'历史模拟'}}</td><td>{{r[phase].dates.length}} 日</td><td class="af-number">{{pct(r[phase].strategies.ensemble.metrics.net_return,true)}}</td>
      <td>{{r[phase].strategies.equal.frozen?'等权冻结':r[phase].strategies.equal.metrics.trades?'等权已成交':'等权未成交'}}</td>
      <td><span v-if="r[phase].strategies.ensemble.frozen" class="flag coral">已冻结</span><span v-else class="flag mint">{{phase==='backtest'?'已复算':'独立记账'}}</span></td>
      <td><a class="link" :href="phase==='backtest'?'#/backtest':'#/journal'">{{phase==='backtest'?'验证':'对账'}}<Icon name="arrow"/></a></td>
    </tr>
    <tr><td>影子观察</td><td>{{shadow}} 日</td><td>—</td><td>独立前瞻</td><td><span class="flag amber">{{days==null?'未获取':days<bench.required_days?'未达标':'待终检'}}</span></td><td><a href="#/shadow" class="link">进度<Icon name="arrow"/></a></td></tr>
    <tr><td>持续模拟</td><td>{{account?.initialized?account.last_day:'—'}}</td><td>{{account?.initialized?pct(account.net_return,true):'—'}}</td><td>{{stage?stateLabel:'未登记'}}</td>
      <td><span class="flag" :class="frozen?'coral':'ice'">{{frozen?'已冻结':!account?'未获取':!account.initialized?'未启用':stage!=='paper'?'仅观察':account.managed?'计划管理':'手动同步'}}</span></td>
      <td><a href="#/account" class="link">账户<Icon name="arrow"/></a></td></tr>
    </tbody></table></div>
  </section>
  <section class="card priorities">
    <div class="top"><h2>待处理事项</h2><a href="#/resources" class="link">任务与资源 <Icon name="arrow"/></a></div>
    <a v-for="([link,title,detail,action],i) in alerts.slice(0,3)" :key="link" :href="'#/'+link" class="priority">
      <Icon :name="i?'clock':'warn'" :class="i?'amber':'coral'"/><span><b>{{title}}</b><small>{{detail}}</small></span><span class="link">{{action}}<Icon name="arrow"/></span>
    </a>
    <p v-if="!alerts.length">暂无待处理事项</p>
  </section>
 </div>
</div>
</template>
