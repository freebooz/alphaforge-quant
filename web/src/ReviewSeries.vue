<script setup lang="ts">
import {useMarket} from "./marketContext"
const market=useMarket()
import { computed, onBeforeUnmount, ref, shallowRef, watch } from "vue"
import type { Api } from "./research"
import Grid from "./ProfitTable.vue"

type Series = {
  symbol:string; market:string; basis:string; freq:string; feed:string
  first:string; last:string; count:number
}
type Result = { series:Series[]; items:[string,number,number,number,number,number][] }
const props = defineProps<{ api:Api }>()
const page = ref(0), selected = ref(0), reload = ref(0)
const groups = shallowRef<Series[]>([]), rows = shallowRef<Result["items"]>([])
const visible=computed(()=>groups.value.map((g,i)=>({...g,i})).filter(g=>g.market===market.code))
const current = computed(() => visible.value.find(g=>g.i===selected.value))
const busy = ref(false), failed = ref(false)
const frequency:Record<string,string> = { "1d":"日线","1m":"1 分钟","5m":"5 分钟" }
const source:Record<string,string> = { trial:"公开试用", sina:"新浪", bao:"BaoStock" }
const adjustment:Record<string,string> = { raw:"未复权", qfq:"前复权", vendor:"供应商口径" }
let request:AbortController | undefined
function select(event:Event) {
  selected.value = Number((event.target as HTMLSelectElement).value)
  page.value = 0
}
watch([selected,page,reload], async () => {
  request?.abort()
  const req = request = new AbortController()
  rows.value = []
  busy.value = true
  failed.value = false
  try {
    const result = await props.api<Result>("center/review-series?series="+selected.value+"&page="+page.value,{signal:req.signal})
    if (!req.signal.aborted) {
      groups.value = result.series
      if(!current.value&&visible.value.length)selected.value=visible.value[0].i
      else rows.value = result.items
    }
  } catch {
    if (!req.signal.aborted) failed.value = true
  } finally {
    if (!req.signal.aborted) busy.value = false
  }
}, { immediate:true })
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <section v-if="current || failed" class="card">
    <details>
      <summary>历史样本 · {{market.label}}（{{ visible.length }} 组）</summary>
      <p>仅供核对历史记录。不同周期与复权口径分开列示，缺少的时段保持空缺。</p>
      <div class="row" v-if="current">
        <select :value="selected" @change="select" aria-label="历史样本序列">
          <option v-for="g in visible" :key="g.i" :value="g.i">{{ g.symbol }} · {{ frequency[g.freq] || g.freq }} · {{ adjustment[g.basis] || g.basis }}</option>
        </select>
        <span>{{ source[current.feed] || current.feed }} · {{ current.market === 'CN' ? '人民币 · 北京时间' : '美元 · 纽约时间' }}</span>
        <button class="plain" :disabled="busy || !page" @click="page--">上一页</button>
        <small>{{ page+1 }} / {{ Math.ceil(current.count/50) }}</small>
        <button class="plain" :disabled="busy || (page+1)*50>=current.count" @click="page++">下一页</button>
      </div>
      <p v-if="busy" role="status">正在核验样本…</p>
      <template v-else-if="!failed && current">
        <p>{{ current.first }} 至 {{ current.last }}　共 {{ current.count }} 条</p>
        <Grid :headers="['交易时间','开盘','最高','最低','收盘','成交量']"
          :rows="rows.map(([stamp,open,high,low,close,volume])=>[stamp,open,high,low,close,volume.toLocaleString('zh-CN')])"/>
      </template>
    </details>
    <p v-if="failed" class="alert" role="alert">历史样本暂不可用。<button @click="reload++">重试</button></p>
  </section>
</template>
