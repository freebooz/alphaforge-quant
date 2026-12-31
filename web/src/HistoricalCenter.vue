<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {onKpi} from "./workspaceActivity"
import { timeNo } from "./display"
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { type Api, states, money, pct } from "./research";
import Drawer from "./Drawer.vue";
import HistoricalResult from "./HistoricalResult.vue";

const props = defineProps<{ api: Api; editable: boolean }>();
type Inputs = {
  period: string;
  start: string | null;
  end: string | null;
  strategies: string[];
  stress: string[];
  pool: number;
  capital: number;
  symbol: string;
  top: number;
  settlement: string;
  execution: string;
  tif: string;
  offset_bp: number;
  fee: number;
  slippage: number;
  spread: number;
  impact: number;
  participation: number;
  drawdown: number;
  gross: number;
  stop: number;
  take: number;
  trail: number;
  train: number;
  test: number;
  window: string;
  step: number;
  paths: number;
  seed: number;
  mode: string;
};
type Plan = {
  requested: string[];
  available: string[];
  earliest: string;
  precision: string;
  bias: string;
  dataset: string;
  incomplete_days: number;
  days: number;
  missing: [string, string, number][];
  fingerprint: string;
  experiments: number;
  price_coverage?: number;
  ohlcv_coverage?: number;
  uncovered_sessions?: number;
};
type Task = {
  created: string;
  id: string;
  config: Inputs;
  plan: Plan;
  note: string;
  state: string;
  progress: number;
  checkpoints: string[];
  revised: boolean;
  code_changed: boolean;
};
type Dashboard = {
  dataset: string;
  names: Record<string, string>;
  defaults: Inputs;
  counts: Record<string, number>;
  runs: Task[];
};
const dashboard = ref<Dashboard>(),
  form = ref<Inputs>(),
  preview = ref<Plan>(),
  error = ref(""),
  busy = ref(false);
const open = ref(false),
  selected = ref(""),
  watchId = ref(""),
  priority = ref(5),
  repeat = ref(false);
const total = computed(() =>
  Object.values(dashboard.value?.counts || {}).reduce((a, b) => a + b, 0),
);
const stressNames: Record<string, string> = {
  zero: "零成本",
  high: "1.5 倍成本",
  double: "双倍成本",
  extreme: "5 倍成本",
  thin: "容量减半",
  delay: "延迟一日",
  spread: "价差三倍",
  capital: "资金五倍",
  tight: "目标仓位六折",
  best: "同日先止盈",
};
const periods: Record<string, string> = {
  "1m": "近 1 个月",
  "3m": "近 3 个月",
  "6m": "近 6 个月",
  "1y": "近 1 年",
  "3y": "近 3 年",
  "5y": "近 5 年",
  "10y": "近 10 年",
  "15y": "近 15 年",
  "20y": "近 20 年",
  "30y": "近 30 年",
  "40y": "近 40 年",
  "50y": "近 50 年",
  max: "最大历史",
  custom: "自定义",
};

async function guard(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function reload() {
  const d = await props.api<Dashboard>("historical");
  dashboard.value = d;
  if (!form.value) form.value = structuredClone(d.defaults);
  const done = d.runs.find((r) => r.id === watchId.value && r.state === "done");
  if (done) {
    selected.value = done.id;
    watchId.value = "";
  } else if (!selected.value)
    selected.value = d.runs.find((r) => r.state === "done")?.id || "";
}
function create(t?: Task) {
  form.value = JSON.parse(
    JSON.stringify(t?.config || dashboard.value!.defaults),
  );
  repeat.value = !!t;
  preview.value = undefined;
  open.value = true;
  error.value = "";
}
watch(
  form,
  () => {
    preview.value = undefined;
  },
  { deep: true },
);
async function submit() {
  const body = JSON.stringify(
    form.value!.period === "custom"
      ? form.value
      : { ...form.value, start: null, end: null },
  );
  if (!preview.value) {
    const plan = await props.api<Plan>("historical/preview", {
      method: "POST",
      body,
    });
    preview.value = plan;
    return;
  }
  const { id } = await props.api<{ id: string }>(
    `historical?priority=${priority.value}&repeat=${repeat.value}&fingerprint=${preview.value.fingerprint}`,
    { method: "POST", body },
  );
  watchId.value = id;
  open.value = false;
  await reload();
}
async function control(id: string, action: string) {
  await props.api("historical/" + id + "/" + action, { method: "POST" });
  await reload();
}
onMounted(() => {
  guard(reload);

});

onKpi(['backtest'],()=>{if(!open.value)return guard(reload)})
</script>
<template>
  <section class="card" data-testid="historical">
    <div class="top">
      <h2>历史实验</h2>
      <div class="row">
        <button class="plain" @click="guard(reload)">刷新</button
        ><button
          v-if="editable"
          :disabled="!dashboard?.dataset"
          @click="create()"
        >
          创建回测
        </button>
      </div>
    </div>
    <p v-if="error && !open" class="minus" role="alert">{{ error }}</p>
    <template v-if="dashboard">
      <div class="facts">
        <span
          >回测总数<b>{{ total }}</b></span
        >
        <span
          v-for="s in ['running', 'queued', 'done', 'failed', 'paused']"
          :key="s"
          >{{ states[s] }}<b>{{ dashboard.counts[s] || 0 }}</b></span
        >
      </div>
      <p v-if="!dashboard.dataset">
        未找到可用于回测的正式历史归档。共享日线不含完整的历史成分和时点核验证据，不能直接用于此回测。
      </p>
      <p v-else-if="!total">
        按历史成分和可核定日线回放。创建前可检查目标区间、预热期和缺失交易日。
      </p>
      <div class="scroll" v-if="dashboard.runs.length">
        <table>
          <thead>
            <tr>
              <th>实验编号</th>
              <th>策略</th>
              <th>目标区间</th>
              <th>资金 / {{marketInfo.currency}}</th>
              <th>进度</th>
              <th>状态</th>
              <th>检查点</th>
              <th>运行记录</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="t in dashboard.runs"
              :key="t.id"
              :class="{ focus: selected === t.id }"
            >
              <td :title="t.id">
                {{ timeNo(t.id, t.created) }}{{ t.revised ? " · 归档已更新" : "" }}{{ t.code_changed ? " · 旧引擎" : "" }}
              </td>
              <td
                :title="
                  t.config.strategies.map((s) => dashboard?.names[s]).join('、')
                "
              >
                {{ t.config.strategies.length }} 项
              </td>
              <td>{{ t.plan.requested.join(" — ") }}</td>
              <td class="af-number">{{ money(t.config.capital) }}</td>
              <td>{{ t.progress }}%</td>
              <td>{{ states[t.state] }}</td>
              <td :title="t.checkpoints.join('、')">
                {{ t.checkpoints.length }} / {{ t.plan.experiments }}
              </td>
              <td>
                <span class="run-note" tabindex="0" :title="t.note">{{
                  t.note
                }}</span>
              </td>
              <td>
                <button
                  v-if="t.state === 'done'"
                  class="link"
                  @click="selected = t.id"
                >
                  分析
                </button>
                <template v-if="editable">
                  <button
                    v-if="['queued', 'running'].includes(t.state)"
                    class="link"
                    @click="guard(() => control(t.id, 'pause'))"
                  >
                    暂停
                  </button>
                  <button
                    v-if="['paused', 'failed'].includes(t.state)"
                    class="link"
                    @click="guard(() => control(t.id, 'continue'))"
                  >
                    {{ t.state === "failed" ? "重试" : "恢复" }}
                  </button>
                  <button
                    v-if="['queued', 'running', 'paused'].includes(t.state)"
                    class="link"
                    @click="guard(() => control(t.id, 'cancel'))"
                  >
                    取消
                  </button>
                  <button class="link" @click="create(t)">复制</button>
                </template>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </section>
  <HistoricalResult
    v-if="dashboard && selected"
    :key="selected"
    :api="api"
    :id="selected"
    :created="dashboard?.runs.find(t=>t.id===selected)?.created"
    :names="dashboard.names"
    :stress-names="stressNames"
  />
  <Drawer
    v-if="open && form && dashboard"
    title="创建历史回测"
    @close="open = false"
  >
    <form @submit.prevent="guard(submit)">
      <fieldset :disabled="busy" class="historical-form">
        <h3>历史范围与股票池</h3>
        <div class="row">
          <label
            >目标区间<select v-model="form.period">
              <option v-for="(text, value) in periods" :value="value">
                {{ text }}
              </option>
            </select></label
          >
          <button type="button" class="plain" @click="form.period = '50y'">
            最近 50 年
          </button>
          <label
            >历史成分<select v-model="form.pool">
              <option :value="0">可核定全池</option>
              <option v-for="n in [30, 100, 300]" :value="n">
                流动性前 {{ n }}
              </option>
            </select></label
          >
          <label
            >限定单股<input
              v-model.trim="form.symbol"
              :placeholder="'可选，如 '+marketInfo.symbol"
              pattern="[A-Z][A-Z0-9.\-]{0,14}"
          /></label>
        </div>
        <div v-if="form.period === 'custom'" class="row">
          <label>开始<input type="date" required v-model="form.start" /></label
          ><label>结束<input type="date" required v-model="form.end" /></label>
        </div>
        <h3>策略与基准</h3>
        <div class="row">
          <label v-for="(name, k) in dashboard.names" :key="k"
            ><input type="checkbox" v-model="form.strategies" :value="k" />{{
              name
            }}</label
          >
        </div>
        <small
          >日线收盘后决策，后续开盘撮合。模型采用岭回归与逻辑回归，因子和策略版本随实验封存。</small
        >
        <h3>交易与资金</h3>
        <div class="row">
          <label
            >初始{{marketInfo.currency}}<input
              type="number"
              min="1000"
              max="100000000"
              v-model.number="form.capital"
              required
          /></label>
          <label
            >订单<select v-model="form.execution">
              <option value="market">市价</option>
              <option value="limit">限价</option>
              <option value="stop">停止单</option>
              <option value="stop_limit">停止限价</option>
            </select></label
          >
          <label
            >有效期<select v-model="form.tif">
              <option v-for="v in ['DAY', 'GTC', 'IOC', 'FOK']">{{ v }}</option>
            </select></label
          >
          <label v-if="form.execution !== 'market'"
            >偏移 bp<input
              type="number"
              min="0"
              max="1500"
              v-model.number="form.offset_bp"
              required
          /></label>
          <label
            >结算<select v-model="form.settlement">
              <option value="historical">历史规则</option>
              <option v-for="n in [0, 1, 2, 3, 5]" :value="String(n)">
                T+{{ n }}
              </option>
            </select></label
          >
        </div>
        <details>
          <summary>成本、仓位和风控</summary>
          <div class="row">
            <label
              v-for="[k, text, min, max, step] in [
                ['fee', '每笔美分', 0, 100000, 1],
                ['spread', '单边价差 bp', 0, 100, 1],
                ['slippage', '滑点 bp', 0, 100, 1],
                ['impact', '冲击系数', 0, 3, 0.01],
                ['participation', '均量参与率', 0.00001, 0.1, 0.00001],
                ['gross', '目标仓位', 0.01, 0.92, 0.01],
                ['drawdown', '回撤冻结', 0.01, 0.25, 0.01],
                ['stop', '止损 bp', 0, 5000, 1],
                ['take', '止盈 bp', 0, 10000, 1],
                ['trail', '移动止损 bp', 0, 5000, 1],
              ] as const"
            >
              {{ text
              }}<input
                type="number"
                :min="min"
                :max="max"
                :step="step"
                required
                v-model.number="form[k]"
            /></label>
          </div>
          <small
            >比例按小数填写。止盈止损为 0 时关闭，当前参与率
            {{ pct(form.participation) }}。</small
          >
        </details>
        <details>
          <summary>滚动训练、压力情景与资源</summary>
          <div class="row">
            <label
              >窗口<select v-model="form.window">
                <option value="fixed">固定</option>
                <option value="expanding">扩展</option>
              </select></label
            >
            <label
              >训练日<input
                type="number"
                v-model.number="form.train"
                min="126"
                max="2520"
                required
            /></label>
            <label
              >测试日<input
                type="number"
                v-model.number="form.test"
                min="21"
                max="504"
                required
            /></label>
            <label
              >调仓日间隔<input
                type="number"
                v-model.number="form.step"
                min="5"
                max="63"
                required
            /></label>
            <label
              >选股数<input
                type="number"
                v-model.number="form.top"
                min="1"
                max="30"
                required
            /></label>
            <label
              >模拟路径<input
                type="number"
                v-model.number="form.paths"
                min="100"
                max="10000"
                required
            /></label>
            <label
              >随机种子<input
                type="number"
                v-model.number="form.seed"
                min="0"
                max="2147483647"
                required
            /></label>
            <label
              >任务优先级<input
                type="number"
                min="1"
                max="9"
                v-model.number="priority"
                required
            /></label>
            <label
              >保存方式<select v-model="form.mode">
                <option value="audit">完整审计</option>
                <option value="research">快速研究</option>
              </select></label
            >
          </div>
          <div class="row">
            <label v-for="(name, k) in stressNames"
              ><input type="checkbox" v-model="form.stress" :value="k" />{{
                name
              }}</label
            >
          </div>
        </details>
        <div v-if="preview" class="preview">
          <h3>数据预检 · {{ preview.experiments }} 组实验</h3>
          <p>
            目标 {{ preview.requested.join(" — ") }}<br />行情
            {{ preview.available.join(" — ") }}<br />扣除预热及隔离后最早从
            {{ preview.earliest }} 起算，最终以实际合资格样本为准。
          </p>
          <p class="minus">
            成分行情不完整 {{ preview.incomplete_days }} /
            {{ preview.days }} 日。{{ preview.bias }}
          </p>
          <p>归档内成分有效价格覆盖 {{ pct(preview.price_coverage) }}，完整日线覆盖 {{ pct(preview.ohlcv_coverage) }}。缺少整日成分清单 {{ preview.uncovered_sessions ?? '待验证' }} 日。退市对价与公司行为覆盖率待验证。</p>
          <details v-if="preview.missing.length">
            <summary>查看缺口</summary>
            <p v-for="g in preview.missing">
              {{ g[0] }} 至 {{ g[1] }} · {{ g[2] }} 日
            </p>
          </details>
          <p>{{ preview.precision }}</p>
          <label
            ><input
              type="checkbox"
              v-model="repeat"
            />相同配置重新执行并保留原记录</label
          >
        </div>
        <p v-if="error" class="minus" role="alert">{{ error }}</p>
        <button :disabled="!form.strategies.length || busy">
          {{ busy ? "处理中…" : preview ? "提交回测" : "检查可用数据" }}
        </button>
      </fieldset>
    </form>
  </Drawer>
  <slot />
</template>
<style scoped>
.historical-form {
  border: 0;
  padding: 0;
  min-width: 0;
}
.historical-form .row {
  flex-wrap: wrap;
  gap: 12px;
  margin: 14px 0;
}
.historical-form label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.historical-form input:not([type="checkbox"]) {
  max-width: 142px;
}
.historical-form details,
.preview {
  margin: 16px 0;
}
.run-note {
  display: inline-block;
  max-width: 26em;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: middle;
}
</style>
