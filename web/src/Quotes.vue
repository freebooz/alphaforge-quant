<script setup lang="ts">
import { timeNo } from "./display"
import { computed, ref, watch } from "vue";
import type { Api, Snapshot, Page } from "./research";
type Bar = {
  date: string;
  symbol: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  split: number;
  dividend: number;
  member?: boolean;
  available_at?: string;
};
const props = defineProps<{
  api: Api;
  sid?: string;
  list: Snapshot[];
  page: Page;
}>();
const sid = ref(""),
  symbol = ref(""),
  limit = ref(64),
  rows = ref<Bar[]>([]),
  error = ref(""),
  busy = ref(false);
const entry = computed(() => props.list.find((s) => s.snapshot === sid.value));
watch(
  () => [props.list, props.sid],
  () => {
    if (!entry.value)
      sid.value =
        props.list.find((s) => s.snapshot === props.sid)?.snapshot ||
        props.list[0]?.snapshot ||
        "";
  },
  { immediate: true },
);
watch(
  sid,
  () => {
    symbol.value = entry.value?.symbols[0] || "";
  },
  { immediate: true },
);
let request = 0;
async function load() {
  const seq = ++request;
  rows.value = [];
  error.value = "";
  if (!symbol.value || !sid.value || props.page !== "prices") return;
  busy.value = true;
  try {
    const bars = await props.api<Bar[]>(
      "snapshots/" +
        sid.value +
        "/bars?" +
        new URLSearchParams({
          symbol: symbol.value,
          limit: String(limit.value),
        }),
    );
    if (seq === request) rows.value = bars;
  } catch (e) {
    if (seq === request) error.value = String(e);
  } finally {
    if (seq === request) busy.value = false;
  }
}
watch([sid, symbol, limit], load, { immediate: true });
const extent = computed(() => {
  const hi = Math.max(...rows.value.map((b) => b.high)),
    lo = Math.min(...rows.value.map((b) => b.low));
  return (v: number) => 6 + ((hi - v) * 185) / (hi - lo || 1);
});
</script>
<template>
  <section class="card">
    <div class="top">
      <h2>
        {{ page === "market" ? "美股研究快照 · XNYS" : "未复权日线 · USD" }}
      </h2>
      <div class="row" v-if="list.length">
        <select v-model="sid" aria-label="行情快照">
          <option v-for="s in list" :key="s.snapshot" :value="s.snapshot">
            {{ s.end }} · {{ timeNo(s.snapshot,s.created) }}
          </option>
        </select>
        <template v-if="page === 'prices'">
          <select v-model="symbol" aria-label="行情代码">
            <option v-for="s in entry?.symbols" :key="s">{{ s }}</option>
          </select>
          <select v-model="limit" aria-label="最近交易日">
            <option v-for="n of [20, 64, 126, 252]" :key="n" :value="n">
              最近 {{ n }} 日
            </option>
          </select></template
        >
      </div>
    </div>
    <template v-if="entry">
      <p>
        {{ entry.source }} · {{ entry.start }} 至 {{ entry.end }} ·
        {{ entry.quality }}
      </p>
      <template v-if="page === 'market'">
        <div class="row">
          <b v-for="s in entry.symbols" :key="s" class="badge"
            >{{ s }}{{ s === "SPY" ? " · 基准" : "" }}</b
          >
        </div>
        <p>
          USD · 纽约交易日。证券清单按实验快照列示，逐日成分以当日资格为准。<a
            class="link"
            href="#/prices"
            >查看日线与公司行动</a
          >
        </p>
      </template>
      <p v-else-if="error" class="alert">
        {{ error }} <button class="plain" @click="load">重试</button>
      </p>
      <p v-else-if="busy">正在核验快照并读取日线…</p>
      <template v-else-if="rows.length">
        <div class="top">
          <b
            >{{ symbol }} · {{ rows.at(-1)?.date.slice(0, 10) }}　收盘
            {{ rows.at(-1)?.close }}</b
          ><small>青色收涨，橙色收跌。除权前后价格直接列示。</small>
        </div>
        <svg
          class="candles"
          :viewBox="'0 0 ' + rows.length * 8 + ' 200'"
          preserveAspectRatio="none"
          role="img"
          :aria-label="symbol + ' 最近 ' + rows.length + ' 日开高低收'"
        >
          <g
            v-for="(r, i) in rows"
            :key="r.date"
            :transform="'translate(' + (i * 8 + 4) + ',0)'"
            :color="r.close >= r.open ? '#4ee8d2' : '#ff9986'"
          >
            <title>
              {{ r.date.slice(0, 10) }}　开 {{ r.open }}　高 {{ r.high }}　低
              {{ r.low }}　收 {{ r.close }}
            </title>
            <path
              :d="'M0 ' + extent(r.high) + ' V' + extent(r.low)"
              stroke="currentColor"
              vector-effect="non-scaling-stroke"
            />
            <rect
              x="-2.7"
              width="5.4"
              :y="extent(Math.max(r.open, r.close))"
              :height="Math.max(1, Math.abs(extent(r.close) - extent(r.open)))"
              fill="currentColor"
            />
          </g>
        </svg>
        <div class="top">
          <small>{{ rows[0].date.slice(0, 10) }}</small
          ><small>{{ rows.at(-1)?.date.slice(0, 10) }}</small>
        </div>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th>交易日</th>
                <th>代码</th>
                <th>开盘</th>
                <th>最高</th>
                <th>最低</th>
                <th>收盘</th>
                <th>成交量</th>
                <th>拆股比</th>
                <th>分红</th>
                <th>成分</th>
                <th>可见时刻</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in [...rows].reverse()" :key="r.date">
                <td>{{ r.date.slice(0, 10) }}</td>
                <td>{{ r.symbol }}</td>
                <td>{{ r.open }}</td>
                <td>{{ r.high }}</td>
                <td>{{ r.low }}</td>
                <td>{{ r.close }}</td>
                <td>{{ r.volume.toLocaleString() }}</td>
                <td>{{ r.split }}</td>
                <td>{{ r.dividend }}</td>
                <td>
                  {{ r.member == null ? "未知" : r.member ? "是" : "否" }}
                </td>
                <td>{{ r.available_at || "按快照口径" }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </template>
    <p v-else>
      尚无训练快照。<a href="#/sources" class="link">导入授权日线</a>
    </p>
  </section>
</template>
<style scoped>
.candles {
  margin-top: 14px;
  width: 100%;
  height: 200px;
  background: repeating-linear-gradient(
    to bottom,
    #203b5b 0 1px,
    transparent 1px 25%
  );
}
</style>
