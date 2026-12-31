<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { computed, ref, watch } from "vue";
import ForwardPanel from "./ForwardPanel.vue";
import TradeTrace from "./TradeTrace.vue";
import {
  type Run,
  type Api,
  type Page,
  type Workbench,
  type Account,
  type Refusal,
  stages,
  money,
  pct,
  decimal,
  when,
} from "./research";
const props = defineProps<{
  api: Api;
  run: Run;
  page: Page;
  selected: string;
  editable: boolean;
  bench: Workbench;
}>();
const rid = props.run.report.run_id,
  base = "paper/" + rid;
type Signal = {
  id: string;
  market: string;
  name?: string;
  symbol: string;
  model: string;
  model_version: number;
  horizon: number;
  probability: number;
  expected_return: number;
  expected_excess: number | null;
  confidence: number | null;
  uncertainty: number | null;
  q10: number;
  score: number;
  target_weight: number | null;
  eligible: boolean;
  quantity: number;
  suggested_action?: string;
  action: string;
  expected_cost_cents: number | null;
  risk_check: string;
  reason: string;
  expires_at?: string;
  recorded_at?: string;
  as_of?: string;
  executable: boolean;
};
type Daily = {
  day: string;
  model_state: string;
  source: string;
  executable: boolean;
  reason: string;
  signals: Signal[];
  due?: string;
};
type RecordDay = {
  day: string;
  nav_cents: number;
  cash_cents: number;
  receivable_cents: number;
  reconciled: boolean;
  qualified: boolean;
  prospective: boolean;
  events: {
    symbol?: string;
    quantity?: number;
    status: string;
    price_cents?: number;
    reason?: string;
  }[];
};
type Portfolio = {
  axis: string[];
  day: string;
  weights: number[];
  risk_contribution: number[];
  annual_volatility: number;
  turnover: number;
  cash_weight: number;
  reason: string;
  sector_verified: boolean;
  account_version: number;
};
const methods = {
  equal: "等权",
  risk_parity: "风险平价",
  minimum_variance: "最小方差",
  risk_budget: "风险预算",
  cost: "成本约束",
};
const method = ref("equal"),
  portfolio = ref<Portfolio>(),
  calculating = ref(false),
  problem = ref("");
const account = ref<Account>(),
  daily = ref<Daily>(),
  records = ref<RecordDay[]>([]),
  error = ref(""),
  trace = ref<Refusal>();
const state = computed(() =>
  props.bench.registry.find((v) => v.run_id === rid),
);
const source: Record<string, string> = {
  forward: "前瞻记录",
  catchup: "历史补录",
  "paper-replay": "历史回放",
  none: "未初始化",
};
let seq = 0;
async function load() {
  const request = ++seq;
  try {
    const [a, s, d] = await Promise.all([
      props.api<Account>(base + "/forward"),
      props.page === "signals" && state.value
        ? props.api<Daily>(base + "/signals")
        : undefined,
      props.page === "journal"
        ? props.api<RecordDay[]>(base + "/days?limit=250")
        : [],
    ]);
    if (seq !== request) return;
    if (account.value?.version !== a.version) portfolio.value = undefined;
    account.value = a;
    daily.value = s;
    records.value = d;
    error.value = "";
  } catch (e) {
    if (seq === request) {
      error.value = String(e);
      daily.value = undefined;
      account.value = undefined;
      records.value = [];
      portfolio.value = undefined;
    }
  }
}
watch(() => props.bench, load, { immediate: true });
async function preview() {
  calculating.value = true;
  problem.value = "";
  portfolio.value = undefined;
  try {
    const p = await props.api<Portfolio>(
      base + "/portfolio?method=" + method.value,
    );
    if (p.account_version !== account.value?.version)
      throw Error("账户版本已更新，请刷新后重算。");
    portfolio.value = p;
  } catch (e) {
    problem.value = String(e);
  } finally {
    calculating.value = false;
  }
}
</script>
<template>
  <p v-if="error" class="alert">
    {{ error }} <button class="plain" @click="load">重试</button>
  </p>
  <template v-if="page === 'account'">
    <ForwardPanel
      v-if="state && run.report.protocol.version === bench.protocol"
      :rid="rid"
      :api="api"
      :selected="selected"
      :editable="editable"
      :sid="run.report.snapshot.snapshot"
      @updated="load"
    />
    <p v-else class="notice">
      此历史协议未开放新账户操作。<a href="#/backtest" class="link"
        >回查历史模拟</a
      >
    </p>
    <template v-if="account?.initialized">
      <section class="card">
        <div class="top">
          <h2>持仓与余额 · {{marketInfo.currency}}</h2>
          <span
            >{{ account.last_day }} ·
            {{ state ? stages[state.state] : "只读" }} · 版本
            {{ account.version }}</span
          >
        </div>
        <div class="facts">
          <span
            >可用现金<b>{{ money(account.cash_cents / 100) }}</b></span
          ><span
            >股息应收<b>{{ money(account.receivable_cents / 100) }}</b></span
          ><span
            >持仓市值<b>{{
              money(
                (account.nav_cents -
                  account.cash_cents -
                  account.receivable_cents) /
                  100,
              )
            }}</b></span
          ><span
            >单日盈亏<b>{{
              account.daily_pnl_cents == null
                ? "待日结"
                : money(account.daily_pnl_cents / 100)
            }}</b></span
          ><span
            >最大回撤<b>{{ pct(account.max_drawdown) }}</b></span
          >
        </div>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th>证券</th>
                <th>持仓股数</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(q, k) in account.positions" :key="k">
                <td>{{ k }}</td>
                <td>{{ q }}</td>
                <td>{{ q ? "持仓" : "空仓" }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
      <section class="card">
        <div class="top">
          <h2>组合优化试算</h2>
          <div class="row">
            <select
              v-model="method"
              aria-label="试算方法"
              :disabled="calculating"
              @change="
                portfolio = undefined;
                problem = '';
              "
            >
              <option v-for="(label, k) in methods" :key="k" :value="k">
                {{ label }}
              </option>
            </select>
            <button class="plain" :disabled="calculating" @click="preview">
              计算目标权重
            </button>
          </div>
        </div>
        <p>按账户对应快照计算，不修改持仓、策略或在途模拟委托。</p>
        <p v-if="problem" class="alert">{{ problem }}</p>
        <template v-if="portfolio">
          <p>
            {{ portfolio.day }} · 年化波动
            {{ pct(portfolio.annual_volatility) }} · 换手
            {{ pct(portfolio.turnover) }} · 保留现金
            {{ pct(portfolio.cash_weight) }} ·
            {{ portfolio.sector_verified ? "行业已核验" : "行业约束未核验" }}
          </p>
          <p>{{ portfolio.reason }}</p>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>证券</th>
                  <th>目标权重</th>
                  <th>风险贡献</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(s, i) in portfolio.axis" :key="s">
                  <td>{{ s }}</td>
                  <td class="af-number">{{ pct(portfolio.weights[i]) }}</td>
                  <td class="af-number">{{ pct(portfolio.risk_contribution[i]) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </section>
    </template>
  </template>
  <section v-if="page === 'signals'" class="card">
    <div class="top">
      <h2>所选账户信号</h2>
      <button class="plain" @click="load">刷新信号</button>
    </div>
    <template v-if="daily">
      <p>
        {{ daily.day }} · {{ source[daily.source] || daily.source }} ·
        {{ stages[daily.model_state] }} · {{ daily.reason }}
      </p>
      <p>
        {{
          daily.executable
            ? "在途模拟委托 · " + daily.due
            : "没有可执行模拟委托"
        }}。置信指标为上涨概率偏离 50% 的距离乘二。
      </p>
      <div class="scroll" v-if="daily.signals.length">
        <table>
          <thead>
            <tr>
              <th>代码</th>
              <th>建议操作</th>
              <th>允许模拟</th>
              <th>目标权重</th>
              <th>委托股数</th>
              <th>估计成本 / {{marketInfo.currency}}</th>
              <th>上涨概率</th>
              <th>预期收益</th>
              <th>预期超额</th>
              <th>下行分位</th>
              <th>置信指标</th>
              <th>不确定性</th>
              <th>排名分</th>
              <th>风控</th>
              <th>市场</th>
              <th>名称</th>
              <th>模型</th>
              <th>版本</th>
              <th>周期 / 日</th>
              <th>预测时间</th>
              <th>数据截至</th>
              <th>有效期</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in daily.signals" :key="r.id">
              <td>{{ r.symbol }}</td>
              <td>{{ r.suggested_action || r.action }}</td>
              <td>{{ daily.executable && r.executable ? "是" : "否" }}</td>
              <td>{{ r.eligible ? pct(r.target_weight) : "非成分" }}</td>
              <td>{{ r.quantity }}</td>
              <td>
                {{
                  r.expected_cost_cents == null
                    ? "—"
                    : money(r.expected_cost_cents / 100)
                }}
              </td>
              <td class="af-number">{{ pct(r.probability) }}</td>
              <td class="af-number">{{ pct(r.expected_return) }}</td>
              <td class="af-number">{{ pct(r.expected_excess) }}</td>
              <td class="af-number">{{ pct(r.q10) }}</td>
              <td class="af-number">{{ pct(r.confidence) }}</td>
              <td class="af-number">{{ pct(r.uncertainty) }}</td>
              <td class="af-number">{{ decimal(r.score) }}</td>
              <td>{{ r.risk_check || "—" }}</td>
              <td>{{ r.market || "—" }}</td>
              <td>{{ r.name || "未登记" }}</td>
              <td>{{ r.model || "—" }}</td>
              <td>{{ r.model_version ?? "—" }}</td>
              <td>{{ r.horizon ?? "—" }}</td>
              <td>{{ r.recorded_at ? when(r.recorded_at) : "—" }}</td>
              <td>{{ r.as_of ? when(r.as_of) : "—" }}</td>
              <td>{{ r.expires_at ? when(r.expires_at) : "—" }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <p v-else>
      所选实验尚无信号记录。<a href="#/account" class="link">查看模拟账户</a>
    </p>
  </section>
  <template v-if="page === 'journal'">
    <section class="card">
      <div class="top">
        <h2>持续模拟日结</h2>
        <button class="plain" @click="load">刷新流水</button>
      </div>
      <div class="scroll" v-if="records.length">
        <table>
          <thead>
            <tr>
              <th>交易日</th>
              <th>环境</th>
              <th>净值 / {{marketInfo.currency}}</th>
              <th>现金</th>
              <th>应收</th>
              <th>事件数</th>
              <th>对账</th>
              <th>合格日</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in records" :key="r.day">
              <td>{{ r.day }}</td>
              <td>{{ r.prospective ? "前瞻" : "补录" }}</td>
              <td class="af-number">{{ money(r.nav_cents / 100) }}</td>
              <td class="af-number">{{ money(r.cash_cents / 100) }}</td>
              <td class="af-number">{{ money(r.receivable_cents / 100) }}</td>
              <td>{{ r.events.length }}</td>
              <td>{{ r.reconciled ? "一致" : "异常" }}</td>
              <td>{{ r.qualified ? "是" : "否" }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else>尚无日结记录，历史成交单列。</p>
      <div class="scroll" v-if="records.some((r) => r.events.length)">
        <table>
          <thead>
            <tr>
              <th>执行日</th>
              <th>代码</th>
              <th>状态</th>
              <th>股数</th>
              <th>成交价 / {{marketInfo.currency}}</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="r in records" :key="r.day"
              ><tr v-for="(e, i) in r.events" :key="i">
                <td>{{ r.day }}</td>
                <td>{{ e.symbol || "组合" }}</td>
                <td>{{ e.status }}</td>
                <td>{{ e.quantity ?? "—" }}</td>
                <td>
                  {{ e.price_cents == null ? "—" : money(e.price_cents / 100) }}
                </td>
                <td>{{ e.reason }}</td>
              </tr></template
            >
          </tbody>
        </table>
      </div>
    </section>
    <section class="card">
      <h2>历史模拟成交与资金</h2>
      <p>
        期末现金 {{ money(run.evidence.cash) }} {{marketInfo.currency}} ·
        {{ run.evidence.ledger_ok ? "账本对平" : "账本异常" }} ·
        独立回放，不计入前瞻。
      </p>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>成交日</th>
              <th>决策日</th>
              <th>股票</th>
              <th>成交数量</th>
              <th>成交价 / {{marketInfo.currency}}</th>
              <th>佣金</th>
              <th>价格偏移成本</th>
              <th>剩余现金</th>
              <th>输入</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="e in run.ledger.events.filter((v) => v.quantity)"
              :key="e.id"
            >
              <td>{{ e.day }}</td>
              <td>{{ e.decision }}</td>
              <td>{{ e.symbol }}</td>
              <td>{{ e.quantity }}</td>
              <td class="af-number">{{ money(e.price_cents / 100) }}</td>
              <td class="af-number">{{ money(e.fee_cents / 100) }}</td>
              <td class="af-number">{{ money(e.impact_cents / 100) }}</td>
              <td class="af-number">{{ money(e.cash_cents / 100) }}</td>
              <td><button class="link" @click="trace = e">追溯</button></td>
            </tr>
          </tbody>
        </table>
      </div>
      <TradeTrace
        v-if="trace"
        :api="api"
        :rid="rid"
        :event="trace"
        :fallback="run.evidence.instruments[0]"
        @close="trace = undefined"
      />
    </section>
  </template>
</template>
