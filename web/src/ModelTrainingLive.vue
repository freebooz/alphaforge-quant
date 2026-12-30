<script setup lang="ts">
import { computed, ref } from "vue"
import { useActivity } from "./workspaceActivity"
import { type Api, pct, decimal, when } from "./research"
import { duration, type Efficiency, type Epoch, type Live, useModelFeed } from "./modelMetrics"
import { term, useNumber } from "./display"
import HistoricalPlot from "./HistoricalPlot.vue"
import TrainingResources from "./TrainingResources.vue"

const props=defineProps<{api:Api;efficiency?:Efficiency;warnings?:string[];compact?:boolean}>()
const numberOf=useNumber()
const {snapshot,status:connection}=useActivity()
const {value:live,error,refresh}=useModelFeed<Live>(props.api,"model-center/training/live",
  v=>v?.task?"model-center/training/events":undefined)
defineExpose({refresh})
const task=computed(()=>live.value?.task)
const data=computed(()=>task.value?.epochs??[])
const latest=computed(()=>data.value.at(-1))
const current=computed(()=>task.value?.training&&!task.value.expired&&!error.value?latest.value:undefined)
const pace=computed(()=>current.value?task.value?.pace:null)
const recent=computed(()=>live.value?.recent)
const rate=computed(()=>props.efficiency?.windows.find(w=>w.days===30))
const last=computed(()=>live.value?.last_result)
const delayed=computed(()=>!!error.value||(!task.value&&connection.value==="重连中"))
const trend=ref("收敛")

// Both timestamps come from the server. A client clock offset must not alter
// the queue age, the remaining estimate or the worker heartbeat.
const observed=computed(()=>connection.value==="已连接" && snapshot.value?Date.parse(snapshot.value.observed):0)
const now=computed(()=>Math.max(observed.value,live.value?Date.parse(live.value.as_of):0))
const elapsed=(stamp:string)=>Math.max(0,(now.value-Date.parse(stamp))/1000)
const runtime=computed(()=>task.value?.started?elapsed(task.value.started):undefined)
const device=computed(()=>{
  const worker=snapshot.value?.resources, sample=live.value?.device
  if(!sample || !worker || !observed.value)return sample
  return (worker.time??0)>(sample.time??0)?worker:sample
})
const age=computed(()=>device.value?.time && (!delayed.value || observed.value)
  ? Math.max(0,now.value/1000-device.value.time):null)
const status=computed(()=>{
  const v=live.value
  if(!v)return "同步中"
  if(delayed.value)return "数据过期"
  if(task.value?.expired)return "租约失效"
  if(task.value)return current.value?"训练中":"执行中"
  if(!v.allowed)return "调度暂停"
  if(v.backlog?.state==="证据冲突")return "证据冲突"
  if(v.enabled&&v.missing)return "行情逾期"
  if(v.enabled&&v.backlog?.pending)return "待推进"
  if(v.counts.queued)return "等待执行"
  if(!v.enabled)return v.configured?"已暂停":"未启用"
  return v.every&&v.fresh<v.every?"等待数据":"空闲就绪"
})
const statusTone=computed(()=>{
  if(delayed.value||task.value?.expired||["行情逾期","证据冲突"].includes(status.value))return "critical"
  if(current.value||status.value==="空闲就绪")return "healthy"
  return task.value?"info":"caution"
})
function successTone(w?:{done:number;failed:number}){
  if(!w||!(w.done+w.failed))return "unknown"
  if(!w.failed)return "healthy"
  return w.done?"caution":"critical"
}
const remaining=computed(()=>{
  const e=current.value, p=pace.value
  if(!e||!p||age.value==null||age.value>90)return "—"
  if(p.early_stop)return "已早停"
  if(e.epoch>=e.epochs)return "已跑完"
  const left=p.remaining-elapsed(e.at)
  return left<=0?"待更新":left<1?"不足 1 秒":duration(left)
})
function success(w?:{done:number;failed:number}){
  return w&&w.done+w.failed?pct(w.done/(w.done+w.failed)):"—"
}
const curves=computed<Record<string,number[]>>(()=>{
  const series:Record<string,number[]>={}
  function add(label:string,key:keyof Epoch){
    const values=data.value.map(e=>e[key])
    if(values.length&&values.every(v=>typeof v==="number"))series[label]=values as number[]
  }
  if(trend.value==="收敛"){add("训练损失","training");add("验证损失","validation")}
  else if(trend.value==="吞吐")add("样本 / 秒","samples_per_second")
  else if(trend.value==="耗时")add("秒 / 轮","seconds")
  else {add("进程内存 MiB","memory_mb");add("训练显存 MiB","gpu_mb")}
  return series
})
const alerts=computed(()=>{
  const list=new Set([...(live.value?.alerts??[]),...(props.warnings??[])])
  const tail=data.value.slice(-3)
  if(current.value && tail.length===3 && tail.slice(1).every((r,i)=>r.training<tail[i].training&&r.validation>tail[i].validation))
    list.add("最近三轮训练损失下降、验证损失上升，请复核过拟合风险及最佳检查点。")
  return [...list]
})
</script>

<template>
<section :class="['training-monitor',{card:compact}]" aria-label="全局训练监控">
  <div class="top monitor-head">
    <h2>训练监控</h2>
    <small v-if="live" :class="{delayed}">{{delayed?'上次快照':task?'训练推送':'全局队列'}} · {{when(live.as_of)}}</small>
  </div>
  <p class="alert" v-if="error" role="alert">{{error}} <button class="link" @click="refresh()">重试</button></p>
  <div class="kpi-row" v-if="live" aria-label="训练运行指标">
    <a href="#/runtime?tab=training">
      <small>训练状态</small>
      <strong :data-emphasis="statusTone">{{status}}</strong>
      <small>{{live.enabled?'自动计划':'计划未启用'}}{{live.enabled&&live.every?' · 新增 '+live.fresh+'/'+live.every+' 日':''}}</small>
    </a>
    <a href="#/jobs">
      <small>运行中 / 并发上限</small><strong :data-emphasis="live.counts.paused?'caution':'info'">{{live.running}} / {{device?.training_concurrency??'—'}}</strong>
      <small>排队 {{live.counts.queued||0}} · 暂停 {{live.counts.paused||0}}</small>
    </a>
    <template v-if="task">
      <div>
        <small>当前网络进度</small><strong :data-emphasis="current?'info':'unknown'">{{current?pct(current.epoch/current.epochs):'—'}}</strong>
        <small>{{current?current.epoch+' / '+current.epochs+' 轮':'当前阶段无有效轮次'}}</small>
        <progress v-if="current" :value="current.epoch" :max="current.epochs" aria-label="本网络轮次进度"></progress>
      </div>
      <div tabindex="0" title="用同一折次、同一网络最近最多 5 轮耗时中位数估算，不含下一网络、回放和核验">
        <small>当前网络剩余约</small><strong :data-emphasis="remaining==='—'?'unknown':remaining==='待更新'?'caution':remaining==='已跑完'?'healthy':'info'">{{remaining}}</strong>
        <small>本次已用 {{duration(runtime)}}</small>
      </div>
      <div tabindex="0" title="按最近连续轮次的样本总量除以总耗时计算。单轮耗时取窗口中位数。">
        <small>吞吐 · 样本/秒</small><strong :data-emphasis="pace?.samples_per_second==null?'unknown':'info'">{{decimal(pace?.samples_per_second,0)}}</strong>
        <small>{{pace?'近 '+pace.window+' 轮 · '+decimal(pace.seconds,2)+' 秒/轮':'等待轮次上报'}}</small>
      </div>
    </template>
    <template v-else>
      <a href="#/jobs">
        <small>最近训练结果</small>
        <strong :data-emphasis="!last?'unknown':last.state==='failed'?'critical':'healthy'">{{last?last.state==='done'?'已完成':'失败':'—'}}</strong>
        <small>{{last?when(last.at):'暂无已结束任务'}}</small>
      </a>
      <div v-if="!compact" tabindex="0" title="已完成 ÷（已完成 + 失败）。任务完成不代表模型通过准入。">
        <small>30 日执行成功率</small><strong :data-emphasis="successTone(rate)">{{success(rate)}}</strong>
        <small>{{rate?'完成 '+rate.done+' · 失败 '+rate.failed:'暂无统计'}}</small>
      </div>
      <div v-else><small>累计已完成</small><strong data-emphasis="info">{{live.counts.done||0}}</strong><small>失败 {{live.counts.failed||0}} · 取消 {{live.counts.cancelled||0}}</small></div>
      <div><small>研发异常</small><strong :data-emphasis="alerts.length?'caution':'healthy'">{{alerts.length}} 项</strong>
        <small>{{alerts.length?'查看下方提示':'当前无告警'}}</small></div>
    </template>
    <div tabindex="0" title="过去 24 小时内已结束的任务，按完成数 ÷（完成数 + 失败数）计算，排除取消和暂停。">
      <small>24 小时执行成功率</small><strong :data-emphasis="successTone(recent)">{{success(recent)}}</strong>
      <small>{{recent?'完成 '+recent.done+' · 失败 '+recent.failed:'暂无统计'}}</small>
    </div>
  </div>
  <p v-else-if="!error" role="status">同步训练队列…</p>

  <div class="run-warnings" v-if="live">
    <p v-for="alert in alerts" :key="alert" class="alert">{{alert}}</p>
    <div class="stage">
      <template v-if="task">
        <b :title="task.id" tabindex="0">{{numberOf(task.id)}}</b>
        <span>{{current?term(current.fold)+' · '+term(current.network)+' · '+current.device.toUpperCase():task.note}}</span>
        <span>重试 {{task.retries}} 次</span>
      </template>
      <span v-else-if="live.missing&&!live.alerts.some(a=>a.startsWith('行情逾期'))">最近行情 {{live.day}} · 待补 {{live.next_day}}</span>
      <span v-else-if="!live.missing">{{live.note}}</span>
      <span v-if="live.queued_since">最长排队 {{duration(elapsed(live.queued_since))}}</span>
      <span v-if="live.triggers?.length">最近训练触发条件 · {{live.triggers.join('、')}}</span>
    </div>
  </div>
  <TrainingResources v-if="device" :device="device" :current="current" :age="age" :elapsed="runtime"/>

  <div v-if="task&&latest" class="training-chart">
    <div class="top">
      <h3>{{current?'本轮训练':'最近记录'}} · {{term(latest.fold)}} · {{term(latest.network)}}</h3>
      <select aria-label="训练曲线" v-model="trend"><option v-for="k in ['收敛','吞吐','耗时','资源']" :key="k">{{k}}</option></select>
    </div>
    <div class="chart-grid">
      <HistoricalPlot v-if="Object.keys(curves).length" :days="data.map(e=>'第 '+e.epoch+' 轮')" :series="curves" :precision="trend==='收敛'?6:2" :label="'实时训练'+trend+'曲线'"/>
      <small v-else>该阶段没有可用的资源采样。</small>
      <dl class="losses" aria-label="最近一轮训练指标">
        <div><dt>训练损失</dt><dd>{{decimal(latest.training,6)}}</dd></div>
        <div><dt>验证损失</dt><dd>{{decimal(latest.validation,6)}}</dd></div>
        <div><dt>验证 − 训练</dt><dd>{{decimal(latest.validation-latest.training,6)}}</dd></div>
        <div><dt>最佳验证 · 第 {{latest.best}} 轮</dt><dd><b data-emphasis="healthy">{{decimal(latest.best_loss,6)}}</b></dd></div>
        <div><dt>连续未改善 / 早停阈值</dt><dd><b :data-emphasis="latest.wait?'caution':'info'">{{latest.wait}} / {{latest.patience??'—'}} 轮</b></dd></div>
        <div><dt>本轮学习率</dt><dd>{{latest.lr.toPrecision(3)}}</dd></div>
        <div><dt>训练 / 验证样本</dt><dd>{{latest.train_samples??'—'}} / {{latest.validation_samples??'—'}}</dd></div>
        <div><dt>本轮训练显存</dt><dd>{{latest.gpu_mb==null?'—':latest.gpu_mb+' MiB'}}</dd></div>
      </dl>
    </div>
    <div class="stage">
      <span>{{when(latest.at)}} · 第 {{latest.epoch}} 轮</span><span>恢复 {{latest.resumed}} 轮</span>
      <span>{{latest.checkpoint?'检查点已保存至第 '+latest.epoch+' 轮':'未启用检查点'}}</span>
      <span v-if="pace">预计时间仅覆盖当前网络，按近 {{pace.window}} 轮耗时中位数估算。</span>
    </div>
  </div>
</section>
</template>
<style scoped>
.training-monitor{min-width:0;font-variant-numeric:tabular-nums}
.training-monitor .run-warnings .alert{margin:0 0 6px;padding:6px 10px;font-size:13px}
.monitor-head h2{margin:0}
.monitor-head small{display:inline-flex;align-items:center;gap:7px}
.monitor-head small::before{content:"";width:7px;height:7px;border-radius:50%;background:#54d5b1}
.monitor-head .delayed::before{background:#f6ad61}
progress{height:4px;width:100%;appearance:none;accent-color:#75bfff;border:0;border-radius:4px;overflow:hidden}
progress::-webkit-progress-bar{background:#799bc72b}
progress::-webkit-progress-value{background:#75bfff}
.training-chart{margin-top:16px}
.stage{display:flex;align-items:baseline;gap:6px 16px;flex-wrap:wrap;font-size:13px;color:var(--muted);overflow-wrap:anywhere}
.stage b{color:var(--text)}
.chart-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(300px,34%);gap:20px;align-items:center}
.losses{margin:8px 0;display:grid;font-size:13px}
.losses div{display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px 12px;padding:7px 0;border-bottom:1px solid #86a4c72b}
.losses dt{color:var(--muted)}
.losses dd{margin:0;font-weight:600}
.losses div:first-child dd{color:var(--dq-chart-1)}
.losses div:nth-child(2) dd{color:var(--dq-chart-2)}
@media(max-width:1050px){.chart-grid{grid-template-columns:1fr;gap:0}}
@media(max-width:520px){.training-monitor .kpi-row strong{font-size:18px}.stage{gap:4px 12px}}
</style>
