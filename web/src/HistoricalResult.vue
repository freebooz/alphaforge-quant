<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { timeNo } from "./display"
import { computed, ref, onMounted, onBeforeUnmount, watch } from "vue";
import { type Api, money, pct, when } from "./research";
import Drawer from "./Drawer.vue";
import HistoricalPlot from "./HistoricalPlot.vue";
import HistoricalCandles from "./HistoricalCandles.vue";
type Metric = {
  net_return: number;
  max_drawdown: number;
  cagr: number | null;
  sharpe: number | null;
  orders: number;
  trades: number;
  round_trips: number;
  win_rate: number | null;
  cost_usd: number;
  unresolved: number;
  unresolved_loss_return: number;
  final_usd: number;
  trough: string;
  fill_rate: number | null;
  gross_return: number;
};
type Strategy = {
  independent?: { invalid_reasons:string[] };
  event_days?: number[];
  metrics: Metric;
  nav: number[];
  exposure: number[];
  risks: string[];
  stress: Record<string, Metric>;
  ledger?: string[];
  trade_days: number[];
  worst_day?: number | null;
  windows: number[];
  crises: Record<string, number>;
  costs: Record<string, number>;
  monthly: Record<string, number>;
  contribution: Record<string, number>;
  reasons: Record<string, number>;
  simulation: {
    paths: number;
    loss: number;
    severe: number;
    breach: number;
    returns: number[];
    drawdowns: number[];
  } | null;
};
type Report = {
  ledger_review?: { error?:string; strategies?: Record<string,{invalid_reasons:string[]}> };
  causality?: { prefix_dates:string[] };
  config: { drawdown: number; capital: number };
  index_price_reference?: number[];
  actual: string[];
  days: string[];
  stocks: number;
  plan: {
    requested: string[];
    dataset: string;
    bias: string;
    precision: string;
    calendar: string;
    engine: string;
  };
  strategies: Record<string, Strategy>;
  folds: {
    id: string;
    training: string[];
    maturity: string;
    validation: string[];
    test: string[];
    samples: number;
  }[];
  resources: { seconds: number; peak_mb: number };
  configuration_fingerprint: string;
};
type Review = {
  state: string;
  id?: string;
  stale?: boolean;
  rule?: string;
  completed?: string;
  note?: string;
  results?: Record<string, {
    validation_status: string;
    admission_status: string;
    risk_level: string;
    evidence_confidence: string;
    feedback: { center: string; task: string }[];
  }>;
};
type Event = {
  seq?: number;
  time: string;
  symbol: string;
  id?: string;
  status: string;
  reason?: string;
  signal?: string;
  qty?: number;
  price?: number;
  realized?: number;
  commission?: number;
  execution_cost?: number;
};
type Frame = {
  candles: { day: string; bar: number[] | null; trades: number[] }[];
  day: string;
  as_of: string;
  nav: number;
  cash: number;
  unsettled: number;
  available: number;
  reserved: number;
  receivable: number;
  holdings: Record<string, [number, number, number, boolean]>;
  events: Event[];
  bars: Record<string, number[]>;
};
const props = defineProps<{
  created?: string;
  id: string;
  api: Api;
  names: Record<string, string>;
  stressNames: Record<string, string>;
}>();
const report = ref<Report>(),
  error = ref(""),
  focus = ref(""),
  tab = ref("equity"),
  cursor = ref(0),
  playing = ref(false),
  speed = ref(1);
const frame = ref<Frame>(),
  symbol = ref(marketInfo.benchmark),
  detail = ref<Event>(),
  filter = ref(""),
  metric = ref("nav");
const row = computed(() => report.value?.strategies[focus.value]);
const invalid = computed(() => report.value?.ledger_review?.error ||
  (report.value?.ledger_review?.strategies?.[focus.value]||row.value?.independent)?.invalid_reasons.join("、"));
const review = ref<Review>();
const checking = ref(false);
const reviewError = ref("");
const verdict = computed(() => review.value?.results?.[focus.value]);
const admission: Record<string,string> = {
  RESEARCH: "研究对照", INSUFFICIENT_EVIDENCE: "证据不足",
  REJECTED: "拒绝准入", HISTORICAL_PASSED: "历史通过", WATCHLIST: "观察",
};
async function checkReview() {
  if (checking.value) return;
  checking.value = true;
  reviewError.value = "";
  try {
    review.value = await props.api<Review>(`historical/${props.id}/review`);
  } catch (e) {
    review.value = undefined;
    reviewError.value = (e as Error).message;
  } finally {
    checking.value = false;
  }
}
const labels: Record<string, string> = {
  commission: "佣金",
  spread: "价差",
  slippage: "滑点",
  impact: "冲击",
};
const pages: Record<string, string> = {
  equity: "净值与回撤",
  risk: "滚动与压力",
  cost: "成本与归因",
  replay: "交易回放",
  review: "审核与反馈",
};
const series = computed(() => {
  const list: Record<string, number[]> = {};
  if (!report.value) return list;
  for (const key of new Set([focus.value, "equal", "spy"])) {
    const item = report.value.strategies[key];
    if (!item) continue;
    let peak = report.value.config.capital * 100;
    list[props.names[key]] = item.nav.map((x, i) => {
      peak = Math.max(peak, x);
      return metric.value === "nav"
        ? x / 100
        : metric.value === "drawdown"
          ? (x / peak - 1) * 100
          : (item.exposure[i] / x) * 100;
    });
  }
  if (metric.value === "nav" && report.value.index_price_reference)
    list["SPX 价格参考"] = report.value.index_price_reference;
  return list;
});
const losses = computed(() =>
  Object.entries(row.value?.contribution || {}).sort((a, b) => a[1] - b[1]),
);
const events = computed(() =>
  frame.value?.events.filter(
    (e) =>
      !filter.value ||
      JSON.stringify(e).toUpperCase().includes(filter.value.toUpperCase()),
  ),
);
const current = computed(() => report.value?.days[cursor.value]);
const position = ref(-1);
const nextEventDay = computed(() => (row.value?.event_days || row.value?.trade_days || []).find(i=>i>cursor.value));
function nextEvent() {
  pause();
  if (position.value+1 < (events.value?.length||0)) position.value++;
  else if (nextEventDay.value != null) {
    filter.value="";
    cursor.value=nextEventDay.value;
    position.value=0;
  }
}
watch(filter,()=>{position.value=-1});
let timer: number | undefined,
  request = 0;
function pause() {
  playing.value = false;
  clearTimeout(timer);
}
async function load() {
  const seq = ++request;
  if (tab.value !== "replay" || !row.value?.ledger) return;
  const i = cursor.value;
  try {
    const value = await props.api<Frame>(
      `historical/${props.id}/replay/${focus.value}?offset=${i}&symbol=${encodeURIComponent(symbol.value)}`,
    );
    if (seq !== request) return;
    frame.value = value;
    if (playing.value) {
      if (i + 1 >= report.value!.days.length) pause();
      else
        timer = window.setTimeout(() => {
          cursor.value++;
        }, 1000 / speed.value);
    }
  } catch (e) {
    if (seq !== request) return;
    error.value = (e as Error).message;
    pause();
  }
}
function jump(i: number) {
  pause();
  position.value=-1;
  if (i >= 0) cursor.value = i;
}
function seek(e: EventTarget | null) {
  const target = (e as HTMLInputElement).value;
  if (target) jump(report.value!.days.findIndex((d) => d >= target));
}
function play() {
  position.value=-1;
  if (playing.value) pause();
  else {
    playing.value = true;
    load();
  }
}
watch([cursor, symbol], () => {
  frame.value = undefined;
  load();
});
watch(tab, (value) => {
  if (value === "review") checkReview();
});
watch([focus, tab], () => {
  position.value=-1;
  pause();
  request++;
  frame.value = undefined;
  detail.value = undefined;
  filter.value = "";
  if (cursor.value) cursor.value = 0;
  else load();
});
onMounted(async () => {
  try {
    report.value = await props.api<Report>("historical/" + props.id);
    focus.value =
      Object.keys(report.value.strategies).find((k) => k === "blend") ||
      Object.keys(report.value.strategies)[0];
  } catch (e) {
    error.value = (e as Error).message;
  }
});
onBeforeUnmount(() => {
  request++;
  pause();
});
</script>
<template>
  <p v-if="error" class="minus" role="alert">{{ error }}</p>
  <section v-if="report && row" class="card" data-testid="history-result">
    <div class="top">
      <h2>策略对照 · <span :title="id">{{ timeNo(id, created) }}</span></h2>
      <b>仅供研究 · 未获模拟准入</b>
    </div>
    <p>
      目标 {{ report.plan.requested.join(" — ") }}　实际
      {{ report.actual.join(" — ") }}　合资格股票 {{ report.stocks }} 只　{{
        report.days.length
      }}
      个交易日　本金 {{ money(report.config.capital) }} {{marketInfo.currency}}　回撤冻结线 {{ pct(report.config.drawdown) }}
    </p>
    <small>{{ report.plan.precision }}。{{ report.plan.bias }}</small>
    <p class="alert" v-if="invalid" role="alert">{{ names[focus] }} · 执行证据无效 · {{ invalid }}</p>
    <p v-if="report.causality">已截断未来行情并重算决策 · {{ report.causality.prefix_dates.join('、') }}</p>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>策略</th>
            <th>净收益</th>
            <th>复合年化</th>
            <th>最大回撤</th>
            <th>夏普</th>
            <th>订单</th>
            <th>成交</th>
            <th>往返</th>
            <th>胜率</th>
            <th>成本 / {{marketInfo.currency}}</th>
            <th>不确定资产 / {{marketInfo.currency}}</th>
            <th>风险提示</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(r, k) in report.strategies"
            :key="k"
            :class="{ focus: k === focus }"
          >
            <td>
              <button class="link" @click="focus = String(k)">
                {{ names[k] }}
              </button>
            </td>
            <td :class="r.metrics.net_return < 0 ? 'minus' : 'plus'">
              {{ pct(r.metrics.net_return, true) }}
            </td>
            <td class="af-number">{{ pct(r.metrics.cagr) }}</td>
            <td class="af-number">{{ pct(r.metrics.max_drawdown) }}</td>
            <td>{{ r.metrics.sharpe?.toFixed(2) ?? "—" }}</td>
            <td>{{ r.metrics.orders }}</td>
            <td>{{ r.metrics.trades }}</td>
            <td>{{ r.metrics.round_trips }}</td>
            <td class="af-number">{{ pct(r.metrics.win_rate) }}</td>
            <td class="af-number">{{ money(r.metrics.cost_usd) }}</td>
            <td class="af-number">{{ money(r.metrics.unresolved) }}</td>
            <td>{{ r.risks.join("、") || "—" }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="top controls">
      <select aria-label="查看策略" v-model="focus">
        <option v-for="(_, k) in report.strategies" :value="k">
          {{ names[k] }}
        </option>
      </select>
      <div class="row segment">
        <button
          v-for="(v, k) in pages"
          :class="{ chosen: tab === k }"
          @click="tab = String(k)"
        >
          {{ v }}
        </button>
      </div>
    </div>
    <p class="minus" v-if="row.metrics.unresolved">
      末价隔离持仓和待结算零碎股共
      {{ money(row.metrics.unresolved) }} {{marketInfo.currency}}。若这部分最终无回收，期末收益为
      {{ pct(row.metrics.unresolved_loss_return) }}。
    </p>
    <template v-if="tab === 'review'">
      <div class="top">
        <h3>独立审核 · {{ names[focus] }}</h3>
        <div class="row">
          <a class="link" href="#/profit">盈利能力验证中心</a>
          <button class="plain" :disabled="checking" @click="checkReview">刷新审核</button>
        </div>
      </div>
      <p v-if="reviewError" role="alert" class="minus">{{ reviewError }}</p>
      <p v-else-if="checking">正在核对本次实验的证据摘要…</p>
      <p v-else-if="review?.state === 'unreviewed'">本次回测尚无对应审核。独立验证采用单独的风控和成本设置。</p>
      <template v-else-if="review?.state === 'done' && verdict">
        <p v-if="review.stale" class="minus">数据、引擎或审核规则已更新，以下记录仅供追溯。</p>
        <p :title="review.id">审核批次 {{ timeNo(review.id, review.completed) }} · {{ review.rule }} · {{ review.completed && when(review.completed) }}</p>
        <div class="facts" data-testid="history-verdict">
          <span>验证结果<b>{{ verdict.validation_status }}</b></span>
          <span>准入结论<b>{{ admission[verdict.admission_status] || verdict.admission_status }}</b></span>
          <span>风险等级<b>{{ verdict.risk_level }}</b></span>
          <span>证据可信度<b>{{ verdict.evidence_confidence }}</b></span>
        </div>
        <h3>已登记的复核任务</h3>
        <ul v-if="verdict.feedback.length">
          <li v-for="(item, i) in verdict.feedback" :key="i" style="overflow-wrap:anywhere">{{ item.center }} · {{ item.task }}</li>
        </ul>
        <p v-else>该方案没有新增复核任务。</p>
      </template>
      <p v-else>{{ review?.note || "暂无当前方案的审核结果。" }}</p>
    </template>
    <template v-if="tab === 'equity'">
      <div class="row">
        <label
          >指标<select v-model="metric">
            <option value="nav">净值 / {{marketInfo.currency}}</option>
            <option value="drawdown">回撤 / %</option>
            <option value="exposure">仓位 / %</option>
          </select></label
        >
      </div>
      <HistoricalPlot :days="report.days" :series="series" />
      <details>
        <summary>月度收益</summary>
        <div class="month-list">
          <span v-for="(v, k) in row.monthly" :class="v < 0 ? 'minus' : 'plus'"
            >{{ k }}　{{ pct(v, true) }}</span
          >
        </div>
      </details>
    </template>
    <template v-if="tab === 'risk'">
      <h3>压力情景 · 重新撮合</h3>
      <div v-if="Object.keys(row.stress).length" class="scroll">
        <table>
          <thead>
            <tr>
              <th>实验</th>
              <th>净收益</th>
              <th>最大回撤</th>
              <th>成交率</th>
              <th>成本 / {{marketInfo.currency}}</th>
              <th>期末 / {{marketInfo.currency}}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(v, k) in row.stress">
              <td>{{ stressNames[k] }}</td>
              <td class="af-number">{{ pct(v.net_return) }}</td>
              <td class="af-number">{{ pct(v.max_drawdown) }}</td>
              <td class="af-number">{{ pct(v.fill_rate) }}</td>
              <td class="af-number">{{ money(v.cost_usd) }}</td>
              <td class="af-number">{{ money(v.final_usd) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else>本次未选择人工情景。</p>
      <div class="facts">
        <span v-for="(v, k) in row.crises"
          >{{ k }}<b>{{ pct(v) }}</b></span
        >
      </div>
      <template v-if="row.simulation">
        <h3>区块重采样 · {{ row.simulation.paths }} 条路径</h3>
        <div class="facts">
          <span
            >期末亏损<b>{{ pct(row.simulation.loss) }}</b></span
          ><span
            >损失至少 30%<b>{{ pct(row.simulation.severe) }}</b></span
          >
          <span
            >触及回撤线<b>{{ pct(row.simulation.breach) }}</b></span
          ><span
            >收益 5% 至 95% 分位<b
              >{{ pct(row.simulation.returns[0]) }} 至
              {{ pct(row.simulation.returns[2]) }}</b
            ></span
          >
        </div>
        <small
          >结果仅描述历史净收益样本的重排分布，不能解释为未来盈利概率。</small
        >
      </template>
      <h3>滚动训练与样本外窗口</h3>
      <div v-if="report.folds.length" class="scroll">
        <table>
          <thead>
            <tr>
              <th>模型版本</th>
              <th>训练</th>
              <th>成熟日</th>
              <th>样本</th>
              <th>验证</th>
              <th>样本外</th>
              <th>收益</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(v, i) in report.folds">
              <td>{{ v.id }}</td>
              <td>{{ v.training.join(" — ") }}</td>
              <td>{{ v.maturity }}</td>
              <td>{{ v.samples }}</td>
              <td>{{ v.validation.join(" — ") }}</td>
              <td>{{ v.test.join(" — ") }}</td>
              <td class="af-number">{{ pct(row.windows[i]) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else>本次未选择模型策略。</p>
    </template>
    <template v-if="tab === 'cost'">
      <div class="facts">
        <span
          >同成交量成本前收益<b>{{ pct(row.metrics.gross_return) }}</b></span
        ><span v-for="(v, k) in row.costs"
          >{{ labels[k] }} / {{marketInfo.currency}}<b>{{ money(v) }}</b></span
        >
      </div>
      <p v-for="(v, k) in row.reasons">{{ k }}　{{ v }} 次</p>
      <details open>
        <summary>个股净损益 · 从低到高</summary>
        <div class="month-list">
          <span v-for="[k, v] in losses" :class="v < 0 ? 'minus' : 'plus'"
            >{{ k }}　{{ money(v) }}</span
          >
        </div>
      </details>
    </template>
    <template v-if="tab === 'replay'">
      <p v-if="!row.ledger">
        快速研究未保存逐日账本，可复制任务并切换到完整审计。
      </p>
      <template v-else>
        <div class="row">
          <button @click="play">{{ playing ? "暂停" : "播放" }}</button
          ><button
            class="plain"
            @click="jump(cursor + 1)"
            :disabled="cursor + 1 >= report.days.length"
          >
            单步
          </button>
          <label
            >倍速<input
              type="number"
              min="1"
              max="100"
              v-model.number="speed"
              style="width: 76px"
          /></label>
          <input
            type="date"
            aria-label="跳转日期"
            :value="current"
            :min="report.days[0]"
            :max="report.days.at(-1)"
            @change="seek($event.target)"
          />
          <button
            class="plain"
            @click="jump(row.trade_days.find((i) => i > cursor) ?? 0)"
          >
            下一成交
          </button>
          <button class="plain" @click="nextEvent" :disabled="!frame || (position+1 >= (events?.length||0) && nextEventDay==null)">下一事件</button>
          <button v-if="position>=0" class="plain" @click="position=-1">显示全天事件</button>
          <button
            class="plain"
            v-if="row.worst_day != null"
            @click="jump(row.worst_day)"
          >
            最大单笔亏损
          </button>
          <button
            class="plain"
            @click="jump(report.days.indexOf(row.metrics.trough))"
          >
            最大回撤
          </button>
        </div>
        <input
          type="range"
          aria-label="回放位置"
          min="0"
          :max="report.days.length - 1"
          :value="cursor"
          @input="jump(Number(($event.target as HTMLInputElement).value))"
          style="width: 100%"
        />
        <template v-if="frame">
          <small>{{ frame.as_of }} · 日终持仓及账户快照 · {{marketInfo.currency}}</small>
          <label
            >回放证券<select v-model="symbol" @change="pause">
              <option
                v-for="s in new Set([
                  marketInfo.benchmark,
                  symbol,
                  ...Object.keys(frame.bars),
                ])"
                :value="s"
              >
                {{ s }}
              </option>
            </select></label
          >
          <HistoricalCandles
            v-if="frame.candles"
            :symbol="symbol"
            :candles="frame.candles"
          />
          <div class="facts">
            <span
              >总资产<b>{{ money(frame.nav / 100) }}</b></span
            ><span
              >可用<b>{{ money(frame.available / 100) }}</b></span
            ><span
              >冻结<b>{{ money(frame.reserved / 100) }}</b></span
            ><span
              >待结算<b>{{ money(frame.unsettled / 100) }}</b></span
            ><span
              >应收<b>{{ money(frame.receivable / 100) }}</b></span
            >
          </div>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>持仓</th>
                  <th>股数</th>
                  <th>平均成本</th>
                  <th>开盘</th>
                  <th>最高</th>
                  <th>最低</th>
                  <th>收盘</th>
                  <th>成交量</th>
                  <th>估值</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(v, k) in frame.holdings">
                  <td>{{ k }}</td>
                  <td>{{ v[0] }}</td>
                  <td class="af-number">{{ money(v[2] / v[0] / 100) }}</td>
                  <td v-for="i in [0, 3, 2, 1]">
                    {{ frame.bars[k] ? money(frame.bars[k][i] / 100) : "—" }}
                  </td>
                  <td>{{ frame.bars[k]?.[4] ?? "—" }}</td>
                  <td class="af-number">{{ money(v[1] / 100) }}</td>
                  <td>{{ v[3] ? "隔离" : "持有" }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="top">
            <h3>当日决策与成交 <small v-if="position>=0">事件 {{ position+1 }} / {{ events?.length }}</small></h3>
            <input type="search" placeholder="代码、订单、信号或原因" v-model="filter" />
          </div>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>事件序号</th>
                  <th>时间 UTC</th>
                  <th>证券</th>
                  <th>事件</th>
                  <th>数量</th>
                  <th>价格</th>
                  <th>原因</th>
                  <th>追溯</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(e,i) in position<0 ? events : events?.slice(0,position+1)" :class="{focus:position===i}">
                  <td>{{ e.seq ?? frame.events.indexOf(e)+1 }}</td>
                  <td>{{ e.time.slice(11, 19) }}</td>
                  <td>{{ e.symbol || "—" }}</td>
                  <td>{{ e.status }}</td>
                  <td>{{ e.qty ?? "—" }}</td>
                  <td>{{ e.price ? money(e.price / 100) : "—" }}</td>
                  <td>{{ e.reason || e.signal || "—" }}</td>
                  <td>
                    <button
                      class="link"
                      @click="
                        pause();
                        detail = e;
                      "
                    >
                      详情
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="!events?.length">当日没有匹配的订单或风险事件。</p>
        </template>
      </template>
    </template>
    <details>
      <summary>版本与资源</summary>
      <p>
        {{ report.plan.engine }} · {{ report.plan.calendar }} ·
        {{ report.plan.dataset }}
      </p>
      <p style="overflow-wrap: anywhere">
        {{ report.configuration_fingerprint }}
      </p>
      <small
        >本次执行 {{ report.resources.seconds.toFixed(1) }} 秒，采样内存峰值
        {{ report.resources.peak_mb }} MB。</small
      >
    </details>
  </section>
  <Drawer v-if="detail" title="历史决策追溯" @close="detail = undefined"
    ><p>金额字段以美分记账，时间采用 UTC。</p>
    <pre style="white-space: pre-wrap; overflow-wrap: anywhere">{{
      JSON.stringify(detail, null, 2)
    }}</pre>
  </Drawer>
</template>
<style scoped>
.month-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(176px, 1fr));
  gap: 10px;
  padding: 12px 0;
}
</style>
