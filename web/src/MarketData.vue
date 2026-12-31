<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {onMounted, ref} from 'vue'
import {onKpi} from './workspaceActivity'
import BrowseGrid from './BrowseGrid.vue'
import type {Api} from './research'

type Partition = {
  snapshot: string; day: string; market: string; source: string; revision: number
  parent: string | null; rows:number; members:number; eligible:number
  calendar: string; currency:string; latest_available:string; sha256:string
}
type Bar = {symbol:string; status:string; member:boolean; eligible:boolean; close:number|null; available_at:string}
type Quality = {stream:string;cutoff:string;expected:number;received:number;eligible:number;missing:string[];revisions:Record<string,string>}
const auditSource=ref("")
const quality=ref<Quality>(),startDay=ref(""),endDay=ref(""),asOf=ref("")
const props = defineProps<{api:Api;editable:boolean;cn?:boolean}>()
const venues = marketInfo.exchanges
const auditMarket=ref<string>(venues[0])
const endpoint = "data/partitions"
const market=ref<string>(venues[0]), day=ref(""), source=ref(""), symbols=ref(""), previous=ref("")
const file=ref<File>(), consent=ref(false), busy=ref(false), error=ref("")
const partitions=ref<Partition[]>([]), proof=ref<{manifest:Partition;rows:Bar[]}>()
async function load(){
  partitions.value=(await props.api<{partitions:Partition[]}>(endpoint)).partitions.filter(p=>venues.includes(p.market))
}
async function safely(action:()=>Promise<void>){
  if(busy.value)return
  error.value="";busy.value=true
  try{await action()}catch(e){error.value=String(e)}finally{busy.value=false}
}
async function inspect(snapshot:string){
  proof.value=undefined
  proof.value=await props.api(endpoint+"/"+snapshot)
}
async function audit(){
  quality.value=undefined
  const query=new URLSearchParams({source:auditSource.value,start:startDay.value,end:endDay.value})
  if(asOf.value)query.set("as_of",new Date(asOf.value).toISOString())
  quality.value=await props.api<Quality>("data/coverage/"+auditMarket.value+"?"+query)
}
async function selectSource(partition:Partition){
  auditSource.value=partition.source
  auditMarket.value=partition.market
  const dates=partitions.value.filter(p=>p.source===auditSource.value&&p.market===auditMarket.value).map(p=>p.day).sort()
  endDay.value=dates.at(-1)!
  const earliest=new Date(endDay.value)
  earliest.setUTCDate(earliest.getUTCDate()-365)
  startDay.value=[dates[0],earliest.toISOString().slice(0,10)].sort().at(-1)!
  asOf.value=""
  await audit()
}
async function publish(){
  const input=file.value
  if(!input || !consent.value)return
  if(input.size>8*1024*1024)throw new Error("分区文件上限 8 MB")
  const csv=new TextDecoder("utf-8",{fatal:true,ignoreBOM:true}).decode(await input.arrayBuffer())
  const result=await props.api<Partition>(endpoint+"/"+market.value+"/"+day.value,{
    method:"POST",body:JSON.stringify({
      source:source.value,symbols:symbols.value.split(/[,，\s]+/).filter(Boolean),
      previous:previous.value||undefined,csv,declared:true
    })
  })
  await load()
  await inspect(result.snapshot)
}
onMounted(()=>safely(load))
onKpi(['data'],()=>safely(load))
</script>
<template>
<section class="card" data-testid="market-data">
  <div class="top"><h2>{{marketInfo.label}}日线分区</h2>
    <button class="plain" :disabled="busy" @click="safely(load)">刷新分区</button>
  </div>
  <p>逐日保存原始文件、成分资格及停牌状态。分区仅供数据核验，不触发下单或增加前瞻天数。<span v-if="marketInfo.code==='CN'">深市暂按沪市交易日历校验。</span></p>
  <details v-if="editable">
    <summary>登记或修订日线分区</summary>
    <p class="fields">date,symbol,open,high,low,close,volume,member,status,available_at</p>
    <p>使用 UTF-8 CSV。成分填 1 或 0，交易状态填 open、halt、prelisting 或 delisted。非交易记录量价留空，可见时间须含时区并晚于或等于收盘。</p>
    <form class="row" @submit.prevent="safely(publish)">
      <select aria-label="交易市场" v-model="market"><option v-for="v in venues" :key="v" :value="v">{{v}}</option></select>
      <input type="date" aria-label="分区交易日" v-model="day" required>
      <input v-model.trim="source" placeholder="分区来源" aria-label="分区来源" minlength="2" maxlength="64" required>
      <input v-model.trim="symbols" placeholder="应到代码，逗号分隔" aria-label="应到代码" required>
      <input v-model.trim="previous" placeholder="修订时填写上一快照编号" aria-label="上一快照编号" pattern="[a-f0-9]{24}">
      <input type="file" accept=".csv,text/csv" aria-label="分区文件" required @change="e=>file=(e.target as HTMLInputElement).files?.[0]">
      <label><input v-model="consent" type="checkbox" required>已确认分区数据使用权限</label>
      <button :disabled="!file||!consent||busy">核验并保存分区</button>
    </form>
  </details>
  <form v-if="partitions.length" class="row" @submit.prevent="safely(audit)">
    <label>市场<select v-model="auditMarket" aria-label="核对市场"><option v-for="v in venues" :key="v" :value="v">{{v}}</option></select></label>
    <label>来源<input aria-label="核对来源" v-model.trim="auditSource" required></label>
    <label>从<input type="date" aria-label="核对起日" v-model="startDay" required></label>
    <label>至<input type="date" aria-label="核对止日" v-model="endDay" required></label>
    <label>截至本地时间<input type="datetime-local" step="1" aria-label="核对时点" v-model="asOf"></label>
    <button :disabled="busy">核对交易日</button>
  </form>
  <p v-if="quality" data-testid="coverage" class="notice">
    {{quality.stream}} · 截至 {{new Date(quality.cutoff).toLocaleString("zh-CN")}} 已收 {{quality.received}} / {{quality.expected}} 个已收盘交易日，可用 {{quality.eligible}} 条。按接收时间回看当时版本。
    <span v-if="quality.missing.length" class="minus">缺失 {{quality.missing.join("、")}}</span>
  </p>
  <p v-if="error" class="alert" role="alert">{{error}}</p>
  <div v-if="partitions.length" class="scroll">
    <table><thead><tr><th>市场</th><th>交易日</th><th>来源</th><th>修订</th><th>有效 / 成分 / 应到</th><th>快照</th></tr></thead>
    <tbody><tr v-for="p in partitions" :key="p.snapshot"><td>{{p.market}}</td><td>{{p.day}}</td><td><button type="button" class="link" title="核对该来源的交易日" :disabled="busy" @click="safely(()=>selectSource(p))">{{p.source}}</button></td><td>{{p.revision}}</td>
    <td>{{p.eligible}} / {{p.members}} / {{p.rows}}</td><td><button class="link" :disabled="busy" @click="safely(()=>inspect(p.snapshot))">{{p.snapshot}}</button></td></tr></tbody>
    </table>
  </div>
  <p v-else-if="!busy">暂无已登记分区。</p>
  <div v-if="proof">
    <p>校验通过 · {{proof.manifest.snapshot}} · {{proof.manifest.currency}} · 父快照 {{proof.manifest.parent||"无"}} · SHA-256 {{proof.manifest.sha256}}</p>
    <BrowseGrid :rows="proof.rows" :fields="{symbol:'代码',status:'状态',close:'收盘',eligible:'当日可用',available_at:'可见时间（UTC）'}"/>
  </div>
</section>
</template>
<style scoped>
section{overflow-wrap:anywhere}form{margin:16px 0}input,label{min-width:0;max-width:100%}label:not(:has([type="checkbox"])){display:grid;gap:4px;font-size:13px;color:var(--sub)}.scroll{max-height:385px}
</style>
