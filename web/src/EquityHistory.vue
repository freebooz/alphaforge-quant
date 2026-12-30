<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue"
import { decimal, type Api } from "./research"
import { count, securityName, venue, type EquitySelection } from "./equities"
import Drawer from "./Drawer.vue"
import Grid from "./ProfitTable.vue"

type Bar = {
  date: string; open: number | null; high: number | null; low: number | null
  close: number | null; adj_close: number | null; volume: number | null
  vendor: string; repair_vendor?: string | null; adjustment_type: string
}
const props = defineProps<{ api: Api; selection: EquitySelection }>()
defineEmits<{ close: [] }>()
const { item, snapshot } = props.selection
const start=ref(item.first)
const date = ref(item.last), busy = ref(false), failed = ref(false)
const result = ref<{ items: Bar[]; earlier: string | null }>()
const basis: Record<string, string> = {
  split_adjusted: "拆股调整", raw: "原始", unadjusted: "未复权", vendor: "供应商口径"
}
let request: AbortController | undefined
async function load(end: string) {
  request?.abort()
  const req = request = new AbortController()
  date.value = end
  busy.value = true
  failed.value = false
  result.value = undefined
  try {
    const params = new URLSearchParams({ symbol: item.code, snapshot, start:start.value, end })
    const data = await props.api<NonNullable<typeof result.value>>("center/equities/bars?" + params, { signal: req.signal })
    if (!req.signal.aborted) result.value = data
  } catch {
    if (!req.signal.aborted) failed.value = true
  } finally {
    if (!req.signal.aborted) busy.value = false
  }
}
onMounted(() => load(item.last))
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <Drawer :title="item.code + ' · 历史日线'" @close="$emit('close')">
    <h3>{{ securityName(item) }}</h3>
    <p>{{ venue(item.exchange) }} · {{ item.kind === 'etf' ? 'ETF' : '股票类' }}{{ item.delisted ? ' · 有退市标签' : '' }}
      · {{ item.listed ? '核实上市日 ' + item.listed : item.conflict ? '上市日期有冲突' : '上市日期待核实' }}</p>
    <p>{{ item.first }} 至 {{ item.last }}　共 {{ count(item.rows) }} 条，量价完整 {{ count(item.full) }} 条，待核实 {{ count(item.gaps) }} 个交易日。</p>
    <p class="notice">仅供历史浏览 · 美元 · 原始缺项显示为“—”。各来源的复权口径可能不同。</p>
    <form class="row" @submit.prevent="load(date)">
      <label>起始日 <input type="date" v-model="start" :min="item.first" :max="date" required /></label>
      <label>截至 <input type="date" v-model="date" :min="item.first" :max="item.last" required /></label>
      <button :disabled="busy">查询日线</button>
      <button class="plain" type="button" :disabled="!result?.earlier" @click="result?.earlier && load(result.earlier)">更早 50 条</button>
      <button class="link" type="button" @click="start=item.first;load(item.last)">回到最新</button>
    </form>
    <p v-if="busy" role="status">正在校验历史分区…</p>
    <p v-else-if="failed" class="alert" role="alert">无法核验该版本的行情，请刷新目录后重试。</p>
    <template v-if="result">
      <p role="status" v-if="result.items.length">本页 {{ result.items.at(-1)?.date.slice(0, 10) }} 至 {{ result.items[0].date.slice(0, 10) }} · {{ result.items.length }} 条</p>
      <Grid :headers="['日期','收盘','成交量','开盘','最高','最低','复权收盘','价格口径','行情来源','补录来源']"
        :rows="result.items.map(b => [b.date.slice(0,10), decimal(b.close,6), b.volume == null ? '—' : count(b.volume),
          decimal(b.open,6), decimal(b.high,6), decimal(b.low,6), decimal(b.adj_close,6),
          basis[b.adjustment_type] || b.adjustment_type, b.vendor, b.repair_vendor])"/>
    </template>
  </Drawer>
</template>
