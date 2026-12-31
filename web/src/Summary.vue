<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { useNumber } from "./display"
const numberOf = useNumber()
import { ref, watch, computed } from "vue";
import {
  type Account,
  type Archive,
  type Api,
  type Workbench,
  type Ops,
  type Job,
  type Report,
  pct,
  money,
  states,
  stages,
} from "./research";
type Plan = {
  configured: boolean;
  enabled: boolean;
  missing: boolean;
  day: string;
  note: string;
  run?: string;
};
type Quote = { date: string; close: number };
type Signal = {
  source: string;
  model_state: string;
  day: string;
  reason: string;
  signals: {
    symbol: string;
    action: string;
    suggested_action?: string;
    probability: number;
  }[];
};
const props = defineProps<{
  api: Api;
  report?: Report;
  jobs: Job[];
  history?: Archive;
  bench: Workbench;
  ops?: Ops;
}>();
const account = ref<Account>(),
  plan = ref<Plan>(),
  daily = ref<Signal>(),
  error = ref(""),
  quote = ref<Quote>();
const holdings = computed(() =>
  Object.entries(account.value?.positions || {})
    .filter(([, q]) => q)
    .map(([s, q]) => s + " " + q + " 股")
    .join("、"),
);
let generation = 0;
watch(
  () => [props.bench, props.report],
  async () => {
    const seq = ++generation;
    try {
      const cfg = await props.api<Plan>("automation");
      const id = cfg.run;
      const sid = props.report?.snapshot.snapshot;
      const [a, s, q] = await Promise.all([
        id ? props.api<Account>("paper/" + id + "/forward") : undefined,
        id ? props.api<Signal>("paper/" + id + "/signals") : undefined,
        sid && props.report?.snapshot.symbols.includes(marketInfo.benchmark)
          ? props.api<Quote[]>("snapshots/" + sid + "/bars?symbol=" + marketInfo.benchmark + "&limit=1")
          : undefined,
      ]);
      if (seq !== generation) return;
      plan.value = cfg;
      account.value = a;
      daily.value = s;
      quote.value = q?.[0];
      error.value = "";
    } catch (e) {
      if (seq === generation) {
        account.value = undefined;
        daily.value = undefined;
        plan.value = undefined;
        quote.value = undefined;
        error.value = String(e);
      }
    }
  },
  { immediate: true },
);
</script>
<template>
  <section class="card live-summary">
    <div class="top">
      <h2>自动计划账户 · {{marketInfo.currency}}</h2>
      <a class="link" href="#/resources">双 Agent 自主迭代</a>
      <a href="#/plan" class="link"
        >{{ numberOf(plan?.run) }}　{{
          !plan
            ? "查看计划"
            : !plan.configured
              ? "未启用"
              : !plan.enabled
                ? "已暂停"
                : plan.missing
                  ? "等待行情"
                  : "运行中"
        }}
        ›</a
      >
    </div>
    <p v-if="error" class="alert">{{ error }}</p>
    <template v-if="account?.initialized">
      <div class="facts">
        <span
          >模拟总资产<b>{{ money(account.nav_cents / 100) }}</b></span
        >
        <span
          >累计净收益<b>{{ pct(account.net_return, true) }}</b></span
        >
        <span
          >单日收益<b>{{
            account.daily_return == null
              ? "待日结"
              : pct(account.daily_return, true)
          }}</b></span
        >
        <span
          >最大回撤<b>{{ pct(account.max_drawdown) }}</b></span
        >
        <span
          >持仓敞口<b>{{ pct(account.gross_exposure) }}</b></span
        >
      </div>
      <p>
        {{ account.last_day }} · {{ holdings || "空仓" }} ·
        {{ daily ? stages[daily.model_state] : "—" }} ·
        {{ account.frozen_reason || daily?.reason }}
      </p>
      <p v-if="daily?.signals.length">
        最近信号 {{ daily.day }} ·
        {{ daily.source === "forward" ? "当日记录" : "回放记录" }}　<span
          v-for="s in daily.signals.slice(0, 4)"
          :key="s.symbol"
          >{{ s.symbol }} {{ pct(s.probability) }}
          {{ s.suggested_action || s.action }}　</span
        >
      </p>
    </template>
    <p v-else-if="plan">尚无自动计划账户日结，历史回测与持续模拟分开记录。</p>
    <div class="facts">
      <a href="#/prices"
        >实验快照行情<b>{{ quote ? marketInfo.benchmark+"　" + money(quote.close) : "—" }}</b
        ><small>{{ quote?.date.slice(0, 10) }}</small></a
      >
      <a href="#/quality"
        >归档缺口<b>{{
          history?.available ? history.members.missing + " 条" : "暂无归档"
        }}</b
        ><small>截至 {{ history?.members?.end || "—" }}</small></a
      >
      <a href="#/jobs"
        >最近训练<b>{{ jobs.length ? states[jobs[0].state] : "暂无任务" }}</b
        ><small>{{ jobs[0]?.note }}</small></a
      >
      <a href="#/resources"
        >可用磁盘<b>{{ bench.free_bytes==null?'—':(bench.free_bytes / 2 ** 30).toFixed(2) }} GiB</b
        ><small>逻辑核心 {{ ops?.cpu_count ?? "—" }}</small></a
      >
    </div>
  </section>
</template>
