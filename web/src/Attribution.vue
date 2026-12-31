<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { computed, ref } from "vue";
type Phase = {
  annual: {
    year: string;
    first: string;
    last: string;
    net: number;
    equal: number | null;
    excess: number | null;
    costs_usd: number;
    trades: number;
  }[];
  unavailable: Record<string, string[]>;
  peak: string;
  trough: string;
  recovered: string | null;
  underwater: number;
  tracking_error: number | null;
  information_ratio: number | null;
  rejections: Record<string, number>;
};
const props = defineProps<{
  api: <T>(path: string) => Promise<T>;
  rid: string;
  phase: "backtest" | "paper";
}>();
const report = ref<Record<string, Phase>>(),
  error = ref("");
const data = computed(() => report.value?.[props.phase]);
const pct = (x: number | null) =>
  x === null ? "缺少成交" : (x * 100).toFixed(2) + "%";
async function load(e: Event) {
  if (!(e.target as HTMLDetailsElement).open || report.value) return;
  error.value = "";
  try {
    report.value = await props.api<Record<string, Phase>>(
      "evaluations/" + props.rid + "/attribution",
    );
  } catch (cause) {
    error.value = String(cause);
  }
}
</script>
<template>
  <details class="card" @toggle="load">
    <summary>分年收益、回撤与拒单分析</summary>
    <p v-if="error" class="alert">{{ error }}</p>
    <template v-else-if="data">
      <p v-for="(r, k) in data.unavailable" :key="k" class="alert">
        {{ k === "spy" ? marketInfo.benchmark : "等权" }} 未成交 ·
        {{ r.join("，") }}，不参与持有收益比较。
      </p>
      <p>
        最大回撤从 {{ data.peak }} 开始，于 {{ data.trough }} 触底，{{
          data.recovered ? data.recovered + " 恢复" : "区间末仍未恢复"
        }}。持续 {{ data.underwater }} 个交易日。
      </p>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>实际区间</th>
              <th>融合净收益</th>
              <th>等权</th>
              <th>收益差</th>
              <th>成交</th>
              <th>费用与滑点 / {{marketInfo.currency}}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in data.annual" :key="r.year">
              <td>{{ r.first }} 至 {{ r.last }}</td>
              <td class="af-number">{{ pct(r.net) }}</td>
              <td class="af-number">{{ pct(r.equal) }}</td>
              <td class="af-number">{{ pct(r.excess) }}</td>
              <td>{{ r.trades }}</td>
              <td>{{ r.costs_usd.toFixed(2) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p>
        年化跟踪误差 {{ pct(data.tracking_error) }} · 信息比率
        {{
          data.information_ratio?.toFixed(3) ?? "—"
        }}。跨年收益包含上年末至当年首日的净值变化。
      </p>
      <p v-for="(count, reason) in data.rejections" :key="reason">
        融合策略拒单 {{ count }} 次 · {{ reason }}
      </p>
    </template>
    <p v-else>正在复核账本…</p>
  </details>
</template>
