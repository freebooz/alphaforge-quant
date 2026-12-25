<script setup lang="ts">
import AutomationPanel from "./AutomationPanel.vue";
import Attribution from "./Attribution.vue";
import Workbench from "./Workbench.vue";
import { computed, ref, onMounted, onBeforeUnmount } from "vue";
import EquityChart from "./EquityChart.vue";
import ForwardPanel from "./ForwardPanel.vue";
import "./theme.css";

type Job = {
  id: string;
  state: string;
  note: string;
  created_at: string;
  run_id: string | null;
};
type Metrics = {
  net_return: number;
  max_drawdown: number;
  trades: number;
  final_usd: number;
  sharpe: number | null;
  fee_usd: number;
  impact_usd: number;
};
type Period = {
  dates: string[];
  strategies: Record<
    string,
    { metrics: Metrics; nav: number[]; frozen: boolean }
  >;
};
type Report = {
  run_id: string;
  backtest: Period;
  paper: Period;
  snapshot: {
    snapshot: string;
    schema?: number;
    source: string;
    start: string;
    end: string;
    rows: number;
  };
  diagnostics: {
    hit_rate: number;
    up_share: number;
    predicted_up_share?: number;
    majority_accuracy?: number;
    balanced_accuracy?: number | null;
    auc?: number | null;
    mcc?: number;
    direction_ok?: boolean;
    mae: number;
    count: number;
  };
  forward_days: number;
  reconciled: boolean;
  interval: { low: number; high: number; excess: number };
  gate: { status: string; reason: string };
  limits: string[];
  stress: Record<string, Metrics>;
  models: { model: string; parameters: number; best_epoch: number }[];
  pending: number;
};
type Fill = {
  id: string;
  day: string;
  decision: string;
  symbol: string;
  price_cents: number;
  quantity: number;
  cash_cents: number;
  fee_cents: number;
  impact_cents: number;
};
type Trace = {
  prediction: {
    as_of: string;
    model: string;
    symbol: string;
    probability: number;
    expected_return: number;
    observed_return: number | null;
    ready_at: string | null;
  };
  decision: { reason: string };
};
type History = {
  available: boolean;
  expected_sessions: number;
  index: { start: string; end: string; rows: number };
  members: {
    tickers: number;
    observed: number;
    end: string;
    full_ohlcv: number;
    missing: number;
  };
};
const names: Record<string, string> = {
  ensemble: "融合模型",
  equal: "等权组合",
  spy: "SPY 持有",
  momentum: "动量",
  cash: "现金",
  lightgbm: "LightGBM",
  tcn: "时序网络",
  incremental: "增量候选",
};
const states: Record<string, string> = {
  queued: "排队中",
  running: "进行中",
  failed: "失败",
  done: "已完成",
  cancelled: "已取消",
};
const token = ref(""),
  online = ref(false),
  loginRequired = ref<boolean | null>(null),
  busy = ref(false),
  offline = ref(false),
  useArchive = ref(true),
  selected = ref(""),
  error = ref(""),
  epochs = ref(5);
const jobs = ref<Job[]>([]),
  report = ref<Report>(),
  history = ref<History>(),
  fills = ref<Fill[]>([]),
  trace = ref<Trace>();
const section = ref<"backtest" | "paper">("backtest");
const period = computed(() => report.value?.[section.value]);
const target = computed(() => period.value?.strategies.ensemble.metrics);
const active = computed(() =>
  jobs.value.find((j) => ["running", "queued"].includes(j.state)),
);
const success = computed(() =>
  jobs.value.filter((j) => j.state === "done" && j.run_id),
);
const pct = (v: number | null) =>
  v == null ? "待结算" : (100 * v).toFixed(2) + "%";
const money = (v: number) =>
  v.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
let timer: number | undefined,
  latest = "",
  generation = 0;
async function api<T>(url: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch("/api/v1/" + url, {
    ...options,
    headers: {
      ...(loginRequired.value
        ? { Authorization: "Bearer " + token.value.trim() }
        : {}),
      "Content-Type": "application/json",
      ...options.headers,
    },
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw Error(
      typeof err.detail === "string" ? err.detail : "请求失败 " + res.status,
    );
  }
  return res.json();
}
async function guard(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await action();
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}
async function openReport(id: string) {
  if (report.value?.run_id === id) return;
  const seq = ++generation;
  const [item, ledger] = await Promise.all([
    api<Report>("evaluations/" + id),
    api<{ events: Fill[] }>("paper/" + id + "/ledger"),
  ]);
  if (seq !== generation) return;
  report.value = item;
  fills.value = ledger.events.filter((e) => e.quantity);
  trace.value = undefined;
}
async function refresh() {
  const [list, archive] = await Promise.all([
    api<Job[]>("jobs"),
    api<History>("history"),
  ]);
  jobs.value = list;
  history.value = archive;
  online.value = true;
  const id = success.value[0]?.run_id;
  if (id && id !== latest) {
    await openReport(id);
    latest = id;
  }
}
async function start() {
  const key = crypto.randomUUID();
  await api("training-runs", {
    method: "POST",
    headers: { "Idempotency-Key": key },
    body: JSON.stringify({
      epochs: epochs.value,
      offline: offline.value,
      archive:
        !selected.value && !!history.value?.available && useArchive.value,
      snapshot_id: selected.value || null,
    }),
  });
  await refresh();
}
async function stop(id: string) {
  await api("jobs/" + id + "/cancel", { method: "POST" });
  await refresh();
}
async function inspect(e: Fill) {
  trace.value = await api<Trace>(
    "predictions/" +
      [report.value?.run_id, e.decision, e.symbol].join("-") +
      "/trace",
  );
}

async function connect() {
  const res = await fetch("/health/ready", { cache: "no-store" });
  if (!res.ok) throw Error("服务器暂未就绪");
  const info = await res.json();
  loginRequired.value = info.login_required !== false;
  if (!loginRequired.value) await refresh();
}
onMounted(() => {
  guard(connect);

  timer = window.setInterval(() => {
    if (online.value && !document.hidden) guard(refresh);
  }, 6000);
});
onBeforeUnmount(() => {
  clearInterval(timer);
});
function logout() {
  generation++;
  online.value = false;
  token.value = "";
  selected.value = "";

  report.value = undefined;
  trace.value = undefined;
  history.value = undefined;
  jobs.value = [];
  fills.value = [];
  latest = "";
  error.value = "";
}
</script>
<template>
  <header>
    <div class="wrap top">
      <b class="brand"
        ><svg width="30" height="30" viewBox="0 0 32 32">
          <rect width="32" height="32" rx="8" fill="#107969" />
          <path
            d="M6 24 15 7 25 24M11 20 16 16 22 20"
            stroke="white"
            stroke-width="2.5"
            fill="none"
          /></svg
        >AlphaForge <span>Quant</span></b
      >
      <div class="row">
        <small class="badge">仅模拟 · 实盘关闭</small
        ><button
          v-if="online && loginRequired"
          class="plain"
          @click="logout"
          :disabled="busy"
        >
          退出
        </button>
      </div>
    </div>
  </header>
  <main class="wrap">
    <section v-if="!online && !loginRequired" class="card login">
      <h1>量化研究工作台</h1>
      <button v-if="error" @click="guard(connect)">重新连接</button>
      <p v-else>正在读取本机实验…</p>
    </section>
    <form
      v-if="!online && loginRequired"
      class="card login"
      @submit.prevent="guard(refresh)"
    >
      <small>ALPHAFORGE &nbsp; / &nbsp; LOCAL</small>
      <h1>量化研究工作台</h1>
      <p>查看行情覆盖、训练结果与模拟账本。密钥仅在当前页面内存中使用。</p>
      <label for="token">本地访问密钥</label
      ><input
        id="token"
        v-model="token"
        type="password"
        autocomplete="off"
        placeholder=".env 中的 AFQ_TOKEN"
        required
      /><button :disabled="busy">进入工作台</button>
    </form>
    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <template v-if="online">
      <div class="top title">
        <div>
          <small>美股研究 &nbsp; / &nbsp; 本地实验</small>
          <h1>策略验证</h1>
        </div>
        <form class="row" @submit.prevent="guard(start)">
          <label
            >训练轮数
            <input
              type="number"
              v-model.number="epochs"
              min="1"
              max="50"
              required /></label
          ><label v-if="!selected && history?.available"
            ><input type="checkbox" v-model="useArchive" /> 归档子集</label
          ><label v-if="!selected && (!history?.available || !useArchive)"
            ><input type="checkbox" v-model="offline" /> 仅用缓存</label
          ><button :disabled="busy || !!active">启动实验</button>
        </form>
      </div>
      <Workbench
        :api="api"
        :rid="report?.run_id"
        :selected="selected"
        @select="(id) => (selected = id)"
      />
      <AutomationPanel
        :api="api"
        :seed="selected || report?.snapshot.snapshot || ''"
        :epochs="epochs"
        @changed="guard(refresh)"
      />
      <div v-if="active" class="card top notice" role="status">
        <strong>{{ states[active.state] }} · {{ active.note }}</strong
        ><button
          class="plain"
          :disabled="busy"
          @click="guard(() => stop(active!.id))"
        >
          取消任务
        </button>
      </div>
      <p class="alert" v-if="jobs[0]?.state === 'failed'">
        最近任务失败 · {{ jobs[0].note }}
      </p>
      <section class="card archive" v-if="history?.available">
        <b>50 年历史归档</b
        ><span
          >指数 {{ history.index.start }} 至 {{ history.index.end }} ·
          {{ history.index.rows.toLocaleString() }} 日</span
        ><span
          >历年成分股 {{ history.members.tickers.toLocaleString() }} 个代码 ·
          截至 {{ history.members.end }} ·
          {{ history.members.observed.toLocaleString() }} 条有效价格</span
        ><span>缺失 {{ history.members.missing }} 条</span>
      </section>
      <div class="card" v-if="!report">
        <h2>暂无完成的实验</h2>
        首次启动会校验行情并训练模型，完成后自动显示结果。
      </div>
      <template v-if="report && period && target">
        <section class="top controls">
          <div class="row segment">
            <button
              :class="{ chosen: section === 'backtest' }"
              @click="section = 'backtest'"
            >
              滚动回测</button
            ><button
              :class="{ chosen: section === 'paper' }"
              @click="section = 'paper'"
            >
              历史模拟
            </button>
          </div>
          <select
            aria-label="选择实验"
            :disabled="busy"
            :value="report.run_id"
            @change="
              (e) =>
                guard(() => openReport((e.target as HTMLSelectElement).value))
            "
          >
            <option v-for="job in success" :key="job.id" :value="job.run_id!">
              {{ new Date(job.created_at).toLocaleString("zh-CN") }} ·
              {{ job.run_id?.slice(0, 8) }}
            </option>
          </select>
        </section>
        <div class="kpis">
          <div class="card">
            <small>融合净收益</small
            ><b :class="target.net_return < 0 ? 'minus' : 'plus'">{{
              pct(target.net_return)
            }}</b>
          </div>
          <div class="card">
            <small>等权基准</small
            ><b>{{
              period.strategies.equal.metrics.trades
                ? pct(period.strategies.equal.metrics.net_return)
                : "未成交"
            }}</b>
          </div>
          <div class="card">
            <small>最大回撤</small><b>{{ pct(target.max_drawdown) }}</b>
          </div>
          <div class="card">
            <small>期末净值 · USD</small><b>{{ money(target.final_usd) }}</b>
          </div>
        </div>
        <div class="grid">
          <section class="card">
            <h2>账户净值 <small>USD</small></h2>
            <small
              >{{ period.dates[0] }} 至 {{ period.dates.at(-1) }} ·
              {{ period.dates.length }} 个交易日</small
            >
            <EquityChart :period="period" :names="names" :money="money" />
          </section>
          <section class="card">
            <h2>准入检查</h2>
            <b class="verdict">{{
              report.gate.status === "rejected" ? "未通过" : "未晋升"
            }}</b>
            <p>{{ report.gate.reason }}</p>
            <hr />
            <p>
              滚动回测净收益差 <b>{{ pct(report.interval.excess) }}</b
              ><br />95% 区间 {{ pct(report.interval.low) }} 至
              {{ pct(report.interval.high) }}
            </p>
            <p>
              账本{{ report.reconciled ? "已对平" : "异常" }} · 封存时前瞻
              {{ report.forward_days }} 天
            </p>
            <small>模拟账户独立起算，历史回放不计为真实前瞻。</small>
          </section>
        </div>
        <section class="card">
          <h2>策略对照</h2>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>策略</th>
                  <th>净收益</th>
                  <th>最大回撤</th>
                  <th>夏普比率</th>
                  <th>成交笔数</th>
                  <th>佣金及滑点 / USD</th>
                  <th>风险状态</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="(s, k) in period.strategies"
                  :key="k"
                  :class="{ focus: k === 'ensemble' }"
                >
                  <td>{{ names[k] }}</td>
                  <td>
                    {{
                      (k === "spy" || k === "equal") && !s.metrics.trades
                        ? "未成交"
                        : pct(s.metrics.net_return)
                    }}
                  </td>
                  <td>{{ pct(s.metrics.max_drawdown) }}</td>
                  <td>{{ s.metrics.sharpe?.toFixed(2) ?? "—" }}</td>
                  <td>{{ s.metrics.trades }}</td>
                  <td>{{ money(s.metrics.fee_usd + s.metrics.impact_usd) }}</td>
                  <td>
                    {{
                      s.frozen
                        ? "只允许减仓"
                        : k !== "cash" && !s.metrics.trades
                          ? "未建仓"
                          : "正常"
                    }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
        <Attribution
          :key="report.run_id"
          :api="api"
          :rid="report.run_id"
          :phase="section"
        />
        <ForwardPanel
          v-if="section === 'paper' && report.snapshot.schema === 2"
          :key="report.run_id"
          :rid="report.run_id"
          :sid="report.snapshot.snapshot"
          :selected="selected"
          :api="api"
        />
        <section class="card" v-if="section === 'paper'">
          <h2>模拟成交与预测追溯</h2>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>成交日</th>
                  <th>股票</th>
                  <th>成交数量</th>
                  <th>价格</th>
                  <th>剩余现金</th>
                  <th>依据</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="e in fills" :key="e.id">
                  <td>{{ e.day }}</td>
                  <td>{{ e.symbol }}</td>
                  <td>{{ e.quantity }}</td>
                  <td>{{ money(e.price_cents / 100) }}</td>
                  <td>{{ money(e.cash_cents / 100) }}</td>
                  <td>
                    <button
                      class="plain"
                      @click="guard(() => inspect(e))"
                      :disabled="busy"
                    >
                      追溯
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="notice" v-if="trace">
            {{ trace.prediction.symbol }} · {{ trace.prediction.model }} ·
            {{ trace.prediction.as_of }} · 上行概率
            {{ pct(trace.prediction.probability) }} · 预期收益
            {{ pct(trace.prediction.expected_return) }} · 实际
            {{ pct(trace.prediction.observed_return) }} ·
            {{ trace.decision.reason }}
          </p>
        </section>
        <section class="card">
          <h2>数据与验证边界</h2>
          <p>
            本次实验使用 {{ report.snapshot.source }}，{{
              report.snapshot.start
            }}
            至 {{ report.snapshot.end }}，共
            {{ report.snapshot.rows.toLocaleString() }} 条。
          </p>
          <p>
            样本外成熟预测 {{ report.diagnostics.count }} 条，方向准确率
            {{ pct(report.diagnostics.hit_rate) }}，同期上涨占比
            {{ pct(report.diagnostics.up_share) }}。双倍成本时净收益
            {{ pct(report.stress["2"].net_return) }}。
          </p>
          <p
            v-if="report.diagnostics.direction_ok !== undefined"
            :class="{ alert: !report.diagnostics.direction_ok }"
          >
            <strong>{{
              report.diagnostics.direction_ok
                ? "方向检查通过"
                : "方向检查未通过"
            }}</strong>
            · 多数类基线
            {{ pct(report.diagnostics.majority_accuracy ?? null) }} ·
            预测上涨占比
            {{ pct(report.diagnostics.predicted_up_share ?? null) }} ·
            平衡准确率 {{ pct(report.diagnostics.balanced_accuracy ?? null) }} ·
            AUC {{ report.diagnostics.auc?.toFixed(3) ?? "—" }} · MCC
            {{ report.diagnostics.mcc?.toFixed(3) ?? "—" }}
          </p>
          <details>
            <summary>查看模型与限制</summary>
            <p v-for="m in report.models" :key="m.model">
              {{ m.model }} · {{ m.parameters }} 参数 · 最佳轮次
              {{ m.best_epoch }}
            </p>
            <p v-for="line in report.limits" :key="line">{{ line }}</p>
          </details>
        </section>
      </template></template
    >
  </main>
</template>
