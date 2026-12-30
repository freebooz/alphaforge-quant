<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, shallowRef } from "vue"
import type { Api } from "./research"
import { count, securityName, venue, type EquityList, type EquitySelection } from "./equities"
import {codeFor} from './dataNav'
import EquityHistory from "./EquityHistory.vue"

const props = defineProps<{ api: Api;delisted?:boolean }>()
const data = shallowRef<EquityList>()
const selection = ref<EquitySelection>()
const term = ref(""), page = ref(0), busy = ref(false), failed = ref(false)
let query = "", request: AbortController | undefined
const size = 12
async function search(p = 0, text = term.value.trim()) {
  request?.abort()
  const req = request = new AbortController()
  busy.value = true
  failed.value = false
  try {
    const params = new URLSearchParams({ q: codeFor(text), delisted:String(!!props.delisted), page: String(p), size: String(size) })
    const result = await props.api<EquityList>("center/equities?" + params, { signal: req.signal })
    if (req.signal.aborted) return
    data.value = result
    query = text
    term.value = text
    page.value = p
  } catch {
    if (!req.signal.aborted) failed.value = true
  } finally {
    if (!req.signal.aborted) busy.value = false
  }
}
onMounted(() => search())
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <section class="card equity-archive">
    <div class="top">
      <h2>{{delisted?'有退市标签的证券':'独立美股历史库'}}</h2>
      <small v-if="data?.summary">{{ data.summary.first }} 至 {{ data.summary.last }} · 仅供浏览</small>
    </div>
    <p v-if="failed" role="alert" class="alert">历史目录读取失败。<button class="link" @click="search()">重新读取</button></p>
    <template v-else-if="data?.summary">
      <div class="facts">
        <span>证券代码（含 ETF）<b>{{ count(data.summary.instruments) }}</b></span>
        <span>日线总数<b>{{ count(data.summary.rows) }}</b></span>
        <span>量价完整<b class="complete">{{ count(data.summary.full) }}</b></span>
        <span>部分字段缺失<b :class="{missing:data.summary.rows>data.summary.full}">{{ count(data.summary.rows - data.summary.full) }}</b></span>
      </div>
      <form class="row" @submit.prevent="search()">
        <input type="search" aria-label="历史证券代码或名称" placeholder="代码或名称，如苹果" maxlength="64" v-model="term" />
        <button :disabled="busy">查询</button>
        <button class="plain" type="button" @click="search(0, '')">全部</button>
        <small role="status">{{ busy ? '正在查询…' : '共 ' + count(data.total) + ' 个代码' }}</small>
        <button class="plain" type="button" :disabled="busy || !page" @click="search(page-1, query)">上一页</button>
        <small v-if="data.total">{{ page+1 }} / {{ Math.ceil(data.total/size) }}</small>
        <button class="plain" type="button" :disabled="busy || (page+1)*size >= data.total" @click="search(page+1, query)">下一页</button>
      </form>
      <div v-if="data.items.length" class="scroll" tabindex="0">
        <table>
          <thead><tr><th>代码</th><th>名称</th><th>市场</th><th>类别</th><th>首笔行情</th><th>末笔行情</th><th>日线数</th><th>量价完整</th><th>待核实天数</th></tr></thead>
          <tbody><tr v-for="s in data.items" :key="s.code">
            <td><button class="link" @click="selection={item:s, snapshot:data.summary.snapshot}">{{ s.code }}</button></td>
            <td><span class="security-name" :title="securityName(s)" tabindex="0">{{ securityName(s) }}</span></td>
            <td>{{ venue(s.exchange) }}</td><td>{{ s.kind === 'etf' ? 'ETF' : '股票类' }}{{ s.delisted ? ' · 退市标签' : '' }}</td>
            <td>{{ s.first }}</td><td>{{ s.last }}</td><td>{{ count(s.rows) }}</td><td>{{ count(s.full) }}</td><td>{{ count(s.gaps) }}</td>
          </tr></tbody>
        </table>
      </div>
      <p v-else>未找到匹配的历史代码或名称。</p>
      <small>点击代码查看每日量价。首笔行情日期不代表上市日。全库另有 {{ count(data.summary.gaps) }} 个证券交易日待核实，未计入日线总数。与下方研究快照存在重叠。</small>
    </template>
    <p v-else-if="busy" role="status">正在校验证券目录…</p>
    <p v-else>独立浏览库未接入。{{delisted?'暂无可核验的退市标签，不以退出指数推断退市。':'可在历史归档中按证券查询。'}}<button class="link" @click="search()">刷新目录</button></p>
    <EquityHistory v-if="selection" :api="api" :selection="selection" @close="selection=undefined" />
  </section>
</template>

<style scoped>
.equity-archive{display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
.security-name{display:block;max-width:24ch;text-overflow:ellipsis;white-space:nowrap;overflow:hidden}
.equity-archive input{max-width:100%}
.equity-archive .facts{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:4px 0}
.facts .complete{color:var(--dq-success)}
.facts .missing{color:var(--dq-warning)}
@media(max-width:850px){.equity-archive .facts{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
