<script setup lang="ts">
import {inject,onMounted,onBeforeUnmount,ref} from 'vue'
import type {Api} from './research'
import {useMarket,type Coverage,coverageKey} from './marketContext'

const props=defineProps<{api:Api}>()
const market=useMarket()
const data=inject(coverageKey)!,failure=ref('')
const controller=new AbortController()
let timer:ReturnType<typeof setTimeout>
async function refresh(){
 clearTimeout(timer)
 try{
  const next=await props.api<Coverage>('center/shared',{signal:controller.signal})
  if(controller.signal.aborted)return
  if(next.market!==market.code)throw Error('市场数据与当前工作空间不匹配')
  data.value=next
  failure.value=''
 }catch(e){
  if(controller.signal.aborted)return
  data.value=undefined
  failure.value=e instanceof Error?e.message:'无法读取行情'
 }finally{
  if(!controller.signal.aborted)timer=setTimeout(refresh,60000)
 }
}
onMounted(refresh)
onBeforeUnmount(()=>{data.value=undefined;controller.abort();clearTimeout(timer)})
</script>
<template>
 <div class="market-coverage" aria-label="当前市场数据范围">
  <strong>{{market.label}}共享日线</strong>
  <template v-if="data">
   <template v-if="data.bars">
    <a href="#/market?tab=shared">{{data.symbols.toLocaleString()}} 个代码</a>
    <a :href="'#/prices?tab=history&snapshot=shared&symbol='+encodeURIComponent(data.examples[0])">{{data.bars.toLocaleString()}} 条</a>
    <span>{{data.first_day}} 至 {{data.last_day}}</span>
   </template>
   <template v-else>
    <a href="#/sources">尚未接入共享日线 · 查看数据源</a>
    <span v-if="!data.feeds.length">没有启用的共享行情订阅</span>
    <span v-else>{{data.feeds.length}} 个订阅 · {{[...new Set(data.feeds.map(f=>f.note||'等待首次采集'))].join('、')}}</span>
   </template>
   <span>分区登记 {{data.partitions.toLocaleString()}} 条</span>
   <span>成分历史归档 {{data.archives.toLocaleString()}} 版</span>
   <span v-if="data.bars&&!data.archives">共享行情不含历史成分证据</span>
   <span v-if="data.bars&&data.feeds.some(f=>f.note?.includes('授权'))"><a href="#/sources">部分自动订阅待授权</a></span>
  </template>
  <template v-else-if="failure"><span role="alert">{{failure}}</span><button class="link" @click="refresh">重试</button></template>
  <span v-else>正在核对数据范围…</span>
 </div>
</template>
<style scoped>
.market-coverage{display:flex;align-items:center;gap:6px 18px;flex-wrap:wrap;font-size:14px;line-height:22px;color:#bed4ec;background:#041d40;border:1px solid #245184;padding:8px 14px;border-radius:6px;font-variant-numeric:tabular-nums}
.market-coverage strong{color:#f5f9ff}
.market-coverage a{color:#65beff;text-decoration:underline;text-underline-offset:3px}
.market-coverage [role=alert]{color:#ffbc99}
</style>
