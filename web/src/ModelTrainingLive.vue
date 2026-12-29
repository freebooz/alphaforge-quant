<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue"
import { type Api, pct, decimal, when } from "./research"
import { duration, type Efficiency, type Epoch, type Live, useModelFeed } from "./modelMetrics"
import { term, useNumber } from "./display"
import HistoricalPlot from "./HistoricalPlot.vue"

const props=defineProps<{api:Api;efficiency?:Efficiency;warnings?:string[];compact?:boolean}>()
const numberOf=useNumber()
const {value:live,error,refresh}=useModelFeed<Live>(props.api,"model-center/training/live",
  v=>v?.task||v?.counts.queued?3000:10000,v=>v?.task?"model-center/training/events":undefined)
defineExpose({refresh})
const task=computed(()=>live.value?.task)
const latest=computed(()=>task.value?.epochs.at(-1))
const current=computed(()=>task.value?.training&&!task.value.expired?latest.value:undefined)
const device=computed(()=>live.value?.device)
const rate=computed(()=>props.efficiency?.windows.find(w=>w.days===30))
const total=computed(()=>rate.value?rate.value.done+rate.value.failed:0)
const alerts=computed(()=>[...new Set([...(live.value?.alerts||[]),...(props.warnings||[])])])
const status=computed(()=>{
 const v=live.value
 if(!v)return "同步中"
 if(task.value?.expired)return "租约失效"
 if(task.value)return current.value?"训练中":"执行中"
 if(!v.allowed)return "调度暂停"
 if(v.counts.queued)return "等待执行"
 if(!v.enabled)return v.configured?"已暂停":"未启用"
 return v.every&&v.fresh<v.every?"等待数据":"空闲就绪"
})
const trend=ref("收敛")
const now=ref(Date.now())
let clock=0
onMounted(()=>{clock=window.setInterval(()=>{if(task.value&&!document.hidden)now.value=Date.now()},1000)})
onBeforeUnmount(()=>window.clearInterval(clock))
const elapsed=(stamp:string)=>Math.max(0,(now.value-new Date(stamp).valueOf())/1000)
const remaining=computed(()=>current.value&&current.value.remaining>0&&!error.value?
 duration(Math.max(0,current.value.remaining-elapsed(current.value.at))):"—")
const data=computed(()=>{
 const last=latest.value
 return task.value?.epochs.filter(e=>e.fold===last?.fold&&e.network===last.network)||[]
})
const curves=computed<Record<string,number[]>>(()=>{
 const series:Record<string,number[]>={}
 function add(label:string,key:keyof Epoch){
   const values=data.value.map(e=>e[key])
   if(values.every(v=>typeof v==="number"))series[label]=values as number[]
 }
 if(trend.value==="收敛"){add("训练损失","training");add("验证损失","validation")}
 else if(trend.value==="吞吐")add("样本 / 秒","samples_per_second")
 else if(trend.value==="耗时")add("秒 / 轮","seconds")
 else {add("进程内存 MiB","memory_mb");add("训练显存 MiB","gpu_mb")}
 return series
})
const overfit=computed(()=>{
 const tail=data.value.slice(-3)
 return tail.length===3&&tail.slice(1).every((r,i)=>r.training<tail[i].training&&r.validation>tail[i].validation)
})
</script>
<template>
<section :class="{card:compact}" aria-label="全局训练监控">
  <div class="top"><h2>研发运行</h2><small v-if="live">全局队列 · {{when(live.as_of)}} 更新</small></div>
  <p class="alert" v-if="error" role="alert">{{error}} · 正在重试</p>
  <div class="kpi-row" v-if="live">
    <a href="#/runtime?tab=schedule"><small>自动研发</small><strong>{{status}}</strong><small>{{live.enabled?'计划已启用':'计划未启用'}}{{live.every?' · 新增日 '+live.fresh+'/'+live.every:''}}</small></a>
    <a href="#/jobs"><small>训练任务</small><strong>{{live.counts.running||0}} / {{device?.training_concurrency}}</strong><small>排队 {{live.counts.queued||0}} · 暂停 {{live.counts.paused||0}}</small></a>
    <div><small>当前网络进度</small><strong>{{current?pct(current.epoch/current.epochs):'—'}}</strong><small>{{current?term(current.fold)+' · '+current.epoch+'/'+current.epochs+' 轮':task?'当前阶段无轮次':'暂无训练'}}</small></div>
    <div><small>当前网络剩余约</small><strong>{{remaining}}</strong><small>{{task?.started?'本次运行 '+duration(elapsed(task.started)):'等待任务'}}</small></div>
    <div v-if="!compact"><small>近 30 日训练成功率</small><strong>{{rate&&total?pct(rate.done/total):'—'}}</strong><small>{{rate?'成功 '+rate.done+' · 失败 '+rate.failed:'统计中'}}</small></div>
    <div v-else><small>最新训练 / 验证损失</small><strong>{{decimal(latest?.training)}}</strong><small>验证 {{decimal(latest?.validation)}}</small></div>
    <div><small>研发异常</small><strong :class="{minus:alerts.length}">{{alerts.length}} 项</strong><small>进程心跳 {{live.age==null?'未知':duration(live.age)+'前'}}</small></div>
  </div>
  <p v-else-if="!error" role="status">同步训练队列…</p>
  <div class="run-warnings" tabindex="-1" v-if="live">
    <p v-for="alert in alerts" :key="alert" class="alert">{{alert}}</p>
    <p v-if="overfit" class="alert">最近三轮训练损失下降而验证损失上升，请复核过拟合风险及最佳检查点。</p>
    <p v-if="task" class="task-note"><b>{{numberOf(task.id)}}</b> · {{task.note}} · 重试 {{task.retries}} 次</p>
    <small v-else>{{live.note}}</small>
    <small v-if="live.triggers?.length">　最近训练触发条件 · {{live.triggers.join('、')}}</small>
  </div>
  <div v-if="task&&latest" class="training-chart">
    <div class="top"><h3>{{term(latest.fold)}} · {{term(latest.network)}} · 最近训练记录</h3>
      <select aria-label="训练曲线" v-model="trend"><option v-for="k in ['收敛','吞吐','耗时','资源']" :key="k">{{k}}</option></select>
    </div>
    <HistoricalPlot v-if="Object.keys(curves).length" :days="data.map(e=>'第 '+e.epoch+' 轮')" :series="curves" :precision="trend==='收敛'?6:2" :label="'实时训练'+trend+'曲线'"/>
    <small v-else>该阶段没有可用的资源采样。</small>
    <div class="run-details">
      <span>最佳验证 {{decimal(latest.best_loss,6)}} · 第 {{latest.best}} 轮</span><span>未改善 {{latest.wait}} 轮</span>
      <span>学习率 {{latest.lr.toPrecision(3)}}</span><span>{{decimal(latest.samples_per_second,0)}} 样本/秒</span>
      <span>恢复 {{latest.resumed}} 轮</span><span>{{latest.checkpoint?'检查点已保存至第 '+latest.epoch+' 轮':'未启用检查点'}}</span>
    </div>
  </div>
  <details v-if="device" :open="!!task"><summary>训练资源 · 进程 CPU {{decimal(device.cpu_cores,2)}} 核 · 内存 {{device.memory_mb??'—'}} MiB · 整卡 GPU 利用率 {{pct(device.gpu_utilization)}}</summary>
    <div class="run-details">
      <span>{{device.collector==='rust'?'Rust 采集':'等待有效采样'}} · 训练设备 {{current?.device||device.train_device||'—'}}</span>
      <span>内存 {{device.memory_mb??'—'}} / {{device.max_memory_mb??'—'}} MiB</span>
      <span>{{device.gpu_name||'GPU 未采样'}} · CUDA 训练{{device.gpu_available==null?'未知':device.gpu_available?'可用':'不可用'}}</span>
      <span v-if="device.gpu_total_mb&&device.gpu_free_mb!=null">整卡可用显存 {{device.gpu_free_mb}} / {{device.gpu_total_mb}} MiB</span>
      <a class="link" href="#/resources">资源监测</a>
    </div>
  </details>
</section>
</template>
<style scoped>
.run-details{display:flex;flex-wrap:wrap;gap:6px 21px;font-size:13px;margin-top:10px;color:var(--muted)}
.training-chart{margin-top:14px}
.task-note{font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.run-warnings{margin:6px 0 8px}
</style>
