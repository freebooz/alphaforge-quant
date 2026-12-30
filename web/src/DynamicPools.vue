<script setup lang="ts">
import { onMounted, ref } from "vue";
import { type Pool, type Api, pct, decimal } from "./research";
const props = defineProps<{ api: Api }>(),
  pools = ref<Pool>(),
  error = ref("");
type Eligibility = {
  day: string;
  as_of: string;
  size: string;
  members: number;
  eligible: number;
  trainable: number;
  rows: {
    symbol: string;
    observed: boolean;
    halted: boolean;
    valid: boolean;
    warm: boolean;
    liquidity_rank: number;
    predict: boolean;
    can_buy: boolean;
    can_sell: boolean;
    ready_day: string | null;
    label_observed: boolean | null;
    train: boolean;
  }[];
};
const day = ref(""),
  asOf = ref(""),
  size = ref("30"),
  filter = ref(""),
  daily = ref<Eligibility>(),
  loading = ref(false),
  issue = ref("");
const yes = (flag: boolean | null) =>
  flag == null ? "未到期" : flag ? "是" : "否";
async function query() {
  loading.value = true;
  issue.value = "";
  daily.value = undefined;
  try {
    const params = new URLSearchParams({ day: day.value, as_of: asOf.value });
    if (size.value !== "all") params.set("size", size.value);
    daily.value = await props.api<Eligibility>("data/dynamic/day?" + params);
  } catch (e) {
    issue.value = String(e);
  } finally {
    loading.value = false;
  }
}
async function load() {
  error.value = "";
  try {
    pools.value = await props.api<Pool>("data/dynamic");
    daily.value = undefined;
    if (pools.value.available) {
      day.value = pools.value.end;
      asOf.value = pools.value.source_end;
    }
  } catch (e) {
    error.value = String(e);
  }
}
onMounted(load);
</script>
<template>
  <section class="card" data-testid="dynamic">
    <div class="top">
      <h2>按日动态股票池</h2>
      <button class="plain" @click="load">刷新</button>
    </div>
    <p v-if="error" class="alert">{{ error }}</p>
    <template v-else-if="pools?.available">
      <p>
        {{ pools.market }} · {{ pools.start }} 至 {{ pools.end }} ·
        {{ pools.snapshot }} · {{ pools.protocol }}
      </p>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>规模上限</th>
              <th>每日可选</th>
              <th>历年证券数</th>
              <th>训练样本</th>
              <th>预测</th>
              <th>已到期</th>
              <th>AUC</th>
              <th>Rank IC</th>
              <th>预测上涨</th>
              <th>退化</th>
              <th>净收益</th>
              <th>等权</th>
              <th>最大回撤</th>
              <th>阻断</th>
              <th>复算一致</th>
              <th>用时 / 秒</th>
              <th>峰值 / MB</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="p in pools.pools" :key="p.size">
              <td>{{ p.size === "all" ? "全部" : p.size }}</td>
              <td>{{ p.min_pool ?? "—" }} 至 {{ p.max_pool ?? "—" }}</td>
              <td>{{ p.unique_symbols ?? "—" }}</td>
              <td>{{ p.train_samples ?? "—" }}</td>
              <td>{{ p.predictions ?? "—" }}</td>
              <td>{{ p.actuals ?? "—" }}</td>
              <td class="af-number">{{ decimal(p.auc) }}</td>
              <td class="af-number">{{ decimal(p.rank_ic) }}</td>
              <td class="af-number">{{ pct(p.up_share) }}</td>
              <td :class="{ minus: p.degenerate }">
                {{ p.degenerate == null ? "—" : p.degenerate ? "是" : "否" }}
              </td>
              <td class="af-number">{{ pct(p.net_return) }}</td>
              <td class="af-number">{{ pct(p.equal_return) }}</td>
              <td class="af-number">{{ pct(p.max_drawdown) }}</td>
              <td :class="{ minus: p.blocked }">
                <span class="truncate" tabindex="0" :title="p.blocked">{{
                  p.blocked || "否"
                }}</span>
              </td>
              <td>
                {{
                  p.replay_match == null ? "—" : p.replay_match ? "是" : "否"
                }}
              </td>
              <td class="af-number">{{ decimal(p.seconds, 1) }}</td>
              <td class="af-number">{{ decimal(p.peak_mb, 1) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p>
        扩池研究和所选固定池实验分开统计。未获可靠交易或结算数据的样本不计作已完成交易。
      </p>
      <h3>历史资格与标签成熟</h3>
      <form class="row" @submit.prevent="query">
        <label
          >决策日
          <input
            v-model="day"
            type="date"
            required
            :min="pools.source_start"
            :max="pools.source_end"
        /></label>
        <label
          >截至
          <input
            v-model="asOf"
            type="date"
            required
            :min="day"
            :max="pools.source_end"
        /></label>
        <select aria-label="股票池上限" v-model="size">
          <option v-for="p in pools.pools" :key="p.size" :value="p.size">
            {{ p.size === "all" ? "全部" : p.size + " 股" }}
          </option>
        </select>
        <button class="plain" :disabled="loading">查询当日资格</button>
      </form>
      <p v-if="issue" class="alert">{{ issue }}</p>
      <template v-if="daily">
        <div class="top">
          <p>
            {{ daily.day }} · 截至 {{ daily.as_of }} ·
            {{ daily.size === "all" ? "全部" : daily.size + " 股" }} · 成分
            {{ daily.members }} · 可预测 {{ daily.eligible }} · 可训练
            {{ daily.trainable }}
          </p>
          <input
            v-model.trim="filter"
            type="search"
            aria-label="按代码过滤"
            placeholder="查找成分代码"
          />
        </div>
        <div class="scroll">
          <table data-testid="eligibility">
            <thead>
              <tr>
                <th>代码</th>
                <th>有行情</th>
                <th>停牌</th>
                <th>有效</th>
                <th>已预热</th>
                <th>流动性排名</th>
                <th>可预测</th>
                <th>可买</th>
                <th>可卖</th>
                <th>标签成熟日</th>
                <th>有标签</th>
                <th>可训练</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="r in daily.rows.filter((r) =>
                  r.symbol.includes(filter.toUpperCase()),
                )"
                :key="r.symbol"
              >
                <td>{{ r.symbol }}</td>
                <td>{{ yes(r.observed) }}</td>
                <td>{{ yes(r.halted) }}</td>
                <td>{{ yes(r.valid) }}</td>
                <td>{{ yes(r.warm) }}</td>
                <td>{{ r.liquidity_rank || "—" }}</td>
                <td>{{ yes(r.predict) }}</td>
                <td>{{ yes(r.can_buy) }}</td>
                <td>{{ yes(r.can_sell) }}</td>
                <td>{{ r.ready_day || "—" }}</td>
                <td>{{ yes(r.label_observed) }}</td>
                <td>{{ yes(r.train) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </template>
    <p v-else-if="pools">
      当前环境尚未发布动态池研究结果。<a href="#/quality" class="link"
        >检查行情分区</a
      >
    </p>
  </section>
</template>
