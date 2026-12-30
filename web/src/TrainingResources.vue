<script setup lang="ts">
import { computed } from "vue"
import { decimal, pct } from "./research"
import { duration, type Epoch, type Live } from "./modelMetrics"

const props = defineProps<{ device: Live["device"]; age: number|null; current?: Epoch; elapsed?: number }>()
const valid = computed(() => props.device.collector === "rust" && props.age != null && props.age <= 90)
const ratio = (used?: number|null, limit?: number|null) =>
  used != null && limit != null && limit > 0 ? used / limit : null
const meters = computed(() => {
  const d = props.device
  const used = d.gpu_total_mb != null && d.gpu_free_mb != null ? d.gpu_total_mb - d.gpu_free_mb : null
  const memory = ratio(used, d.gpu_total_mb)
  return [
    {label:"整卡 GPU 利用率", value:pct(d.gpu_utilization), ratio:d.gpu_utilization,
      note:d.gpu_name || "未检测到显卡"},
    {label:"整卡显存占用", value:pct(memory), ratio:memory, capacity:true,
      note:used == null ? "无显存读数" : used+" / "+d.gpu_total_mb+" MiB"},
    {label:"进程 CPU", value:decimal(d.cpu_cores,2)+(d.cpu_cores==null?"":" 核"),
      ratio:ratio(d.cpu_cores,d.cpu_limit), note:"上限 "+decimal(d.cpu_limit,2)+" 核"},
    {label:"进程内存", value:d.memory_mb==null?"—":d.memory_mb+" MiB", capacity:true,
      ratio:ratio(d.memory_mb,d.max_memory_mb), note:"预算 "+(d.max_memory_mb??"—")+" MiB"}
  ].map(m=>{
    const level = valid.value && m.capacity ? (m.ratio??0) : 0
    const warning = level>=1?"已达上限":level>=.85?"接近上限":""
    const tone = !valid.value||m.value==="—"?"unknown":level>=1?"critical":warning?"caution":"info"
    return {...m,warning,tone}
  })
})
</script>

<template>
<section class="capacity" aria-label="实时训练资源">
  <div class="meters">
    <div v-for="m in meters" :key="m.label" :data-emphasis="m.tone">
      <div class="reading"><span>{{m.label}}</span> <b :data-emphasis="m.tone">{{valid?m.value:'—'}}</b></div>
      <div class="track" aria-hidden="true">
        <i v-if="valid&&m.ratio!=null" :style="{width:Math.max(0,Math.min(m.ratio,1))*100+'%'}"></i>
      </div>
      <small><b v-if="m.warning" :data-emphasis="m.tone">{{m.warning}} · </b>{{valid?m.note:age!=null&&age>90?'心跳已过期':'等待有效采样'}}</small>
    </div>
  </div>
  <details>
    <summary>资源详情 · 整卡 GPU 利用率 {{valid?pct(device.gpu_utilization):'—'}} · 工作进程心跳 {{age==null?'未知':duration(age)+'前'}}</summary>
    <div class="details">
      <span>{{valid?(device.gpu_name||'GPU 未采样'):'采样无效'}} · CUDA 训练{{!valid||device.gpu_available==null?'未知':device.gpu_available?'可用':'不可用'}}</span>
      <span>配置设备 {{device.train_device?.toUpperCase()||'—'}} · 本轮实际设备 {{current?.device.toUpperCase()||'—'}}</span>
      <span>本轮训练分配显存 {{current?.gpu_mb==null?'—':current.gpu_mb+' MiB'}}</span>
      <span>整卡可用显存 {{!valid||device.gpu_free_mb==null?'—':device.gpu_free_mb+' MiB'}}</span>
      <span>时间预算 {{duration(device.max_seconds)}}<template v-if="elapsed!=null && device.max_seconds"> · 剩余 {{duration(device.max_seconds-elapsed)}}</template></span>
      <span>磁盘可用 {{!valid||device.free_bytes==null?'—':decimal(device.free_bytes/2**30,1)+' GiB'}}</span>
      <a class="link" href="#/resources">资源监测</a>
    </div>
    <small>整卡读数包含其他进程。本轮显存取自训练框架，CPU 和内存按工作进程统计。显存或内存占用达到 85% 提醒，达到 100% 标红，仅用于显示。</small>
  </details>
</section>
</template>

<style scoped>
.capacity{margin:8px 0 10px;font-variant-numeric:tabular-nums}
.meters{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px 24px;padding:7px 0}
.reading,.details{display:flex;align-items:baseline;gap:4px 14px;flex-wrap:wrap;font-size:13px;color:var(--muted)}
.reading{justify-content:space-between}
.reading b{color:var(--text);font-size:15px;white-space:nowrap}
.track{height:4px;background:#799bc72b;border-radius:4px;overflow:hidden;margin:6px 0 4px}
.track i{display:block;height:100%;background:var(--kpi-ink);border-radius:4px}
.details{margin:8px 0}
@media(max-width:1080px){.meters{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 18px}}
@media(max-width:520px){.reading{display:grid;gap:2px}.meters{gap:12px}.meters small{font-size:12px}}
</style>
