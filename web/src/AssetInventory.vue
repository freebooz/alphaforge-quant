<script setup lang="ts">
import {onKpi} from "./workspaceActivity"
import {computed,ref,onBeforeUnmount,onMounted} from 'vue'
import type {Api} from './research'
import BrowseGrid from './BrowseGrid.vue'
type Row=Record<string,any>
const props=defineProps<{api:Api}>()
const asset=ref<Row>(),stats=ref<Row>(),error=ref(''),loading=ref(false)
const controller=new AbortController()
const options={signal:controller.signal}

const bytes=(n:number|null)=>n==null?'—':n>=1073741824?(n/1073741824).toFixed(2)+' GiB':n>=1048576?(n/1048576).toFixed(1)+' MiB':(n/1024).toFixed(1)+' KiB'
const items=computed(()=>asset.value?.items?.map((r:Row)=>({...r,first:r.first?.slice(0,10),last:r.last?.slice(0,10),updated:r.updated?.slice(0,19).replace('T',' '),full:r.expected?(100*r.full/r.expected).toFixed(2)+'%':r.full!=null&&r.rows?(100*r.full/r.rows).toFixed(2)+'%':null,bytes:bytes(r.bytes)}))||[])
const total=computed(()=>{const a=Object.values(asset.value?.sizes||{}) as number[]; return a.length&&a.every(v=>v!=null)?a.reduce((s,v)=>s+v,0):null})
const labels:Record<string,string>={raw:'原始文件','center/receipts':'采集回执','center/parts':'已生成分区',snapshots:'快照文件','market-data':'市场日线','browse-us':'独立历史库','browse-samples':'样本库'}
let lastInventory=0
async function load(){
 if(loading.value)return
 loading.value=true;error.value=''
 try{asset.value=await props.api<Row>('center/browser/assets',options);lastInventory=Date.now()}
 catch(e){error.value=String(e)}
 finally{loading.value=false}
}
async function monitor(){
 if(document.hidden)return
 try{
 const cur=await props.api<Row>('center/browser/monitor',options),prev=stats.value
 for(const key of ['rx','tx','read_bytes','write_bytes','container_read','container_write']){
  cur[key+'Rate']=prev&&prev[key]!=null&&cur[key]!=null&&cur[key]>=prev[key]&&cur.stamp>prev.stamp?bytes((cur[key]-prev[key])/(cur.stamp-prev.stamp))+'/s':'—'
 }
 stats.value=cur
 }catch{stats.value=undefined}
}
onMounted(()=>{load();monitor()})
onBeforeUnmount(()=>{controller.abort()})
onKpi(['data'],async()=>{
 await monitor()
 if(!asset.value||Date.now()-lastInventory>60000)await load()
})
</script>
<template>
<section class="card db-view" id="dc-inventory" tabindex="-1">
 <div class="db-head"><h2>数据资产盘点</h2><button class="plain" :disabled="loading" @click="load">{{loading?'正在核查…':'重新盘点'}}</button></div>
 <p v-if="error" class="alert">{{error}}</p>
 <template v-if="asset?.items?.length">
  <div class="row"><strong>数据目录 {{bytes(total)}}</strong><span>来源内唯一身份 {{asset.identities.toLocaleString()}}</span><span>独立库 {{items[2].state}}</span><small>{{new Date(asset.at).toLocaleString()}}</small></div>
  <small>容量按所列目录的文件字节统计，每 5 分钟更新。各来源和快照存在重叠，记录数不累加。归档完整率按已知应有交易日统计。</small>
  <BrowseGrid compact :rows="items" :fields="{name:'数据资产',state:'核验状态',instruments:'代码数',rows:'记录数',first:'首日',last:'末日',full:'量价完整率',missing:'缺失或不完整',bytes:'来源文件大小',updated:'更新时间 UTC',version:'版本'}">
   <template #name="{row}"><a class="link" :href="'#/'+row.route">{{row.name}} ›</a></template>
  </BrowseGrid>
  <div class="row"><small v-for="(v,k) in asset.sizes" :key="k">{{labels[String(k)]||k}} {{bytes(v)}}</small></div>
 </template>
 <details><summary>Rust 查询服务与资源 · 10 秒采样</summary>
 <template v-if="stats">
  <p>累计查询 {{stats.total??'—'}} 次　当前并发 {{stats.active??'—'}}　累计返回 {{stats.rows??'—'}} 条　近 512 次 P95 {{stats.p95_us==null?'—':(stats.p95_us/1000).toFixed(1)+' ms'}}　归档缓存 {{stats.entries}} / {{stats.capacity}}　命中率 {{stats.hits+stats.misses?(100*stats.hits/(stats.hits+stats.misses)).toFixed(1)+'%':'—'}}</p>
  <p>训练进程 CPU {{stats.cpu_utilization==null?'—':(100*stats.cpu_utilization).toFixed(1)+'%'}}　内存 {{stats.memory_mb==null?'—':stats.memory_mb+' MiB'}}　GPU {{stats.gpu_utilization==null?'—':(100*stats.gpu_utilization).toFixed(1)+'%'}}　显存可用 / 总量 {{stats.gpu_free_mb==null?'—':stats.gpu_free_mb+' / '+stats.gpu_total_mb+' MiB'}}　存储可用 {{bytes(stats.free_bytes)}}</p>
  <p>容器网络接收 {{stats.rxRate}}　发送 {{stats.txRate}}　容器读 {{stats.container_readRate}}　写 {{stats.container_writeRate}}</p>
  <p>接口进程线程 {{stats.threads??'—'}}　常驻内存 {{bytes(stats.rss_kib==null?null:stats.rss_kib*1024)}}　进程读 {{stats.read_bytesRate}}　写 {{stats.write_bytesRate}}　GPU 温度 {{stats.temperature==null?'—':stats.temperature+' °C'}}　功耗 {{stats.milliwatts==null?'—':(stats.milliwatts/1000).toFixed(1)+' W'}}</p>
  <small>仅统计本服务进程的行情、数据流、证券与版本明细查询。容器无权限或未取得两个采样点的指标显示 “—”。</small>
 </template><p v-else>暂无可用采样</p>
 </details>
</section>
</template>
