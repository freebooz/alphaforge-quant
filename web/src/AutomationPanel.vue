<script setup lang="ts">
import {useMarket} from "./marketContext"
const settlement=useMarket()
import MarketBacklog from './MarketBacklog.vue'
import type {Backlog} from './modelMetrics'

import {onKpi} from "./workspaceActivity"
import { useNumber } from "./display"
const numberOf = useNumber()
import { ref, computed, onMounted, onBeforeUnmount } from "vue";
import ModelNetwork from "./ModelNetwork.vue";
const network=ref("auto")
type Plan = {
  paper_monitor?:string|null;
  paper_monitor_stopped?:boolean;
  last_recovery?:{day:string;source:string;target:string|null;reason:string};
  requested?:boolean;snapshot?:string;submitted_snapshot?:string;trigger?:string[];monitor?:{matured?:number;regime?:string;drift?:number;brier?:number}
  configured: boolean;
  enabled: boolean;
  version: number;
  day: string;
  epochs: number;
  every: number;
  submitted: number;
  count: number;
  missing: boolean;
  backlog?:Backlog
  next_day: string;
  source: string;
  note: string;
  run: string | null;
  challenger: string | null;
  training?: { state: string; note: string };
  busy: boolean;
  interval_seconds: number;
  updated_at: string;
  annual_cost_usd?:number|null
  intake?:{stream:string;awaiting_timely:boolean;cutoff:string;receipts:{lane:string;received:string}[]}
  archive?: {
    day: string;
    latest?: string;
    note: string;
    checked_at: string;
    next_check?: string;
  };
};
type Daily = {
  day: string;
  source: string;
  reason: string;
  model_state: string;
  executable: boolean;
  due?: string;
  signals: Array<{
    id: string;
    symbol: string;
    score: number;
    probability: number;
    expected_return: number;
    q10: number;
    eligible: boolean;
    target_weight: number | null;
    action: string;
    quantity: number;
  }>;
  events: Array<{
    symbol?: string;
    status: string;
    quantity?: number;
    price_cents?: number;
    reason: string;
  }>;
};
type Account = {
  nav_cents: number;
  cash_cents: number;
  qualified_days: number;
  forward_days: number;
  pending: number;
  matured: number;
  version: number;
  frozen_reason: string;
  last_day: string;
};
const props = defineProps<{
  api: <T>(path: string, options?: RequestInit) => Promise<T>;
  seed: string;
  epochs: number;
  expand?:boolean;
  editable:boolean;
  annualCost?:number|null;
}>();
const emit = defineEmits<{ changed: [] }>();
const plan = ref<Plan>(),
  daily = ref<Daily>(),
  account = ref<Account>(),
  error = ref(""),
  busy = ref(false),
  expanded = ref(!!props.expand),
  reason = ref(""),
  candidate = ref(false),
  file = ref<HTMLInputElement>();
const id = computed(
  () => (candidate.value && plan.value?.challenger) || plan.value?.run,
);
const stages: Record<string, string> = {
  candidate: "候选",
  rejected: "未通过准入",
  shadow: "影子观察",
  validated: "已验证",
  paper: "获准模拟",
  quarantined: "已隔离",
};
const pct = (x: number | null) =>
  x === null ? "—" : (x * 100).toFixed(2) + "%";
const label = computed(() =>
  !plan.value?.configured
    ? "未启用"
    : !plan.value.enabled
      ? "已暂停"
      : plan.value.training?.state === "running"
        ? "训练中"
        : plan.value.note.includes("受阻")
          ? "检查受阻"
          : plan.value.missing
            ? "等待行情"
            : "运行中",
);

async function refresh() {
  const p = await props.api<Plan>("automation");
  plan.value = p;
  if (!id.value || !expanded.value) return;
  const path = "paper/" + id.value;
  daily.value = undefined;
  account.value = undefined;
  const [s, a] = await Promise.all([
    props.api<Daily>(path + "/signals"),
    props.api<Account>(path + "/forward"),
  ]);
  daily.value = s;
  account.value = a;
}
async function run(action = "") {
  if (busy.value || (action && !props.editable)) return;
  busy.value = true;
  error.value = "";
  try {
    if (action === "bars") {
      const csv = file.value?.files?.[0];
      const p = plan.value;
      if (!csv || !p || csv.size > 65536)
        throw Error("选择不超过 64 KiB 的当日日线文件");
      await props.api(
        "automation/bars/" +
          p.next_day +
          "?source=" +
          encodeURIComponent(p.source),
        { method: "POST", headers: { "Content-Type": "text/csv" }, body: csv },
      );
      if (file.value) file.value.value = "";
      action = "tick";
    }
    if (action === "freeze") {
 if(!window.confirm("确认冻结该模拟账户并撤销在途委托？"))return;
      await props.api("risk/freeze", {
        method: "POST",
        body: JSON.stringify({
          run_id: id.value,
          version: account.value?.version,
          reason: reason.value.trim(),
        }),
      });
      reason.value = "";
    } else if (action) {
      const start = action === "start",
        tick = action === "tick";
      await props.api(
        "automation/" + (start ? "start" : tick ? "tick" : "control"),
        {
          method: "POST",
          body: tick
            ? undefined
            : JSON.stringify(
                start
                  ? {
                      snapshot_id: props.seed,
                      network: network.value||null,
                      epochs: props.epochs,
                      source: "AFQ-LocalDaily",
                      every: 20,
                      annual_cost_usd: props.annualCost ?? null,
                    }
                  : { version: plan.value?.version, action },
              ),
        },
      );
      emit("changed");
    }
    await refresh();
  } catch (e) {
    error.value = String(e);
  } finally {
    busy.value = false;
  }
}
onMounted(() => {
  run();

});

onKpi(['training', 'evolution'],()=>{if(!busy.value)return run()})
</script>
<template>
  <section class="card auto" data-testid="auto">
    <div class="top">
      <div class="row">
        <h2>自动运行</h2>
        <b class="state" :class="{ warn: plan?.missing || !plan?.enabled }">{{
          label
        }}</b>
        <small>本地模拟 · 实盘关闭</small>
      </div>
      <button
        class="plain"
        :disabled="busy"
        @click="
          expanded = !expanded;
          run();
        "
      >
        {{ expanded ? "收起计划" : "计划与信号" }}
      </button>
    </div>
    <p class="alert" v-if="error" role="alert">{{ error }}</p>
    <template v-if="plan?.configured">
      <div class="strip">
        <div>
          <small>行情截至</small><b>{{ plan.day }}</b>
        </div>
        <div>
          <small>{{ plan.missing ? '待补交易日' : plan.backlog?.pending?'待推进交易日':'下一交易日' }}</small
          ><b :class="{ minus: plan.missing }">{{ plan.next_day }}</b>
        </div>
        <div>
          <small>训练间隔 · 交易日</small
          ><b
            >{{ Math.max(0, plan.count - plan.submitted) }} /
            {{ plan.every }}</b
          >
        </div>
        <div>
          <small>自动训练 · {{ plan.epochs }} 轮</small
          ><b>{{ plan.training?.note || "等待调度" }}</b>
        </div>
      </div>
      <template v-if="expanded">
        <p>
          {{ plan.note }} · 最近检查
          {{ new Date(plan.updated_at).toLocaleString("zh-CN") }}
        </p>
        <small>计划年度增量运营费 {{plan.annual_cost_usd == null ? "未登记" : plan.annual_cost_usd + " 美元"}}。修改实验参数不影响既有计划。</small>
        <MarketBacklog v-if="plan.backlog" :plan="plan.backlog"/>
        <p v-if="plan.intake" data-testid="feed-policy">待处理日 · 及时行情 {{plan.intake.receipts.some(r=>r.lane==='timely')?"已登记":"未收到"}}，归档 {{plan.intake.receipts.some(r=>r.lane==='archive')?"已登记":"未收到"}}。{{plan.intake.awaiting_timely?"归档暂存至下一次开盘，及时行情优先。":"补录不计入前瞻。"}}</p>
        <p v-if="plan.archive">
          Yahoo 归档上次检查 · {{ plan.archive.note
          }}<span v-if="plan.archive.latest"
            >，上游截至 {{ plan.archive.latest }}</span
          ><span v-if="plan.archive.next_check && Date.parse(plan.archive.next_check)>Date.now() && !plan.backlog?.repair_blockers.length"
            >，下次检查
            {{
              new Date(plan.archive.next_check).toLocaleString("zh-CN")
            }}</span
          >。夜间补录仅用于研究和到期核验。
        </p>
        <p v-if="plan.monitor">成熟标签 {{plan.monitor.matured??"—"}} · 市场状态 {{plan.monitor.regime??"—"}} · 漂移 {{plan.monitor.drift??"—"}} · Brier（布里尔分数） {{plan.monitor.brier??"—"}}</p><p v-if="plan.trigger?.length">训练触发 · {{plan.trigger.join("、")}}</p>
        <p v-if="plan.paper_monitor">当前模拟监测版本 {{numberOf(plan.paper_monitor)}}</p>
        <p v-if="plan.paper_monitor_stopped" class="alert">无可用的已审批模拟账户，已停止汇总监测。冻结和在途订单按各账户独立处理。</p>
        <p v-if="plan.last_recovery">最近模拟监测回退 · {{plan.last_recovery.day}} · {{numberOf(plan.last_recovery.source)}} → {{plan.last_recovery.target?numberOf(plan.last_recovery.target):'停止'}} · {{plan.last_recovery.reason}}</p>
        <div class="row" v-if="editable">
          <button
            class="plain"
            :disabled="busy || !plan.enabled"
            @click="run('tick')"
          >
            立即检查
          </button>
          <button
            class="plain"
            :disabled="busy"
            @click="run(plan.enabled ? 'pause' : 'continue')"
          >
            {{ plan.enabled ? "暂停调度" : "继续调度" }}
          </button>
          <button class="plain" :disabled="busy||!plan.enabled||plan.requested||plan.training?.state!=='done'||plan.submitted_snapshot===plan.snapshot" title="需完成上一轮训练并取得新行情" @click="run('train')">提交重训</button>
          <button
            v-if="['failed', 'cancelled'].includes(plan.training?.state || '')"
            :disabled="busy"
            @click="run('retry')"
          >
            重试训练
          </button>
        </div>
        <p>
          每
          {{ plan.interval_seconds }}
          秒检查一次。暂停会停止后续自动推进，已提交的训练和在途模拟委托保留。新模型先独立观察，不能自行晋升。
        </p>
        <details v-if="editable">
          <summary>接入下一交易日的行情</summary>
          <p>
            仅使用已获授权的 {{ plan.source }} 日线。服务读取数据目录内的
            inbox/{{
              plan.next_day
            }}.csv，也可在此提交。标的和列名须与起始快照一致，包含可见时间
            available_at。
          </p>
          <div class="row">
            <input
              ref="file"
              aria-label="单日增量行情"
              type="file"
              accept=".csv"
            /><button :disabled="busy || !plan.enabled" @click="run('bars')">
              登记并检查
            </button>
          </div>
        </details>
        <hr />
        <div v-if="plan.challenger" class="row">
          <button
            class="plain"
            :disabled="busy"
            @click="
              candidate = !candidate;
              run();
            "
          >
            {{ candidate ? "查看初始模型" : "查看最新候选" }}
          </button>
        </div>
        <template v-if="daily && account">
          <div class="top">
            <h2>模型信号 · {{ daily.day }}</h2>
            <small
              >{{ numberOf(id) }} · {{ stages[daily.model_state] }}</small
            >
          </div>
          <p>
            {{ daily.reason
            }}<span v-if="daily.executable"> · 计划撮合日 {{ daily.due }}</span>
          </p>
          <div class="scroll" v-if="daily.signals.length">
            <table>
              <thead>
                <tr>
                  <th>标的</th>
                  <th>排名分</th>
                  <th>20 日上涨概率</th>
                  <th>预期收益</th>
                  <th>下侧 10% 分位</th>
                  <th>参考权重</th>
                  <th>模拟指令</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="r in daily.signals" :key="r.id">
                  <td>{{ r.symbol }}</td>
                  <td>{{ r.score.toFixed(3) }}</td>
                  <td class="af-number">{{ pct(r.probability) }}</td>
                  <td class="af-number">{{ pct(r.expected_return) }}</td>
                  <td class="af-number">{{ pct(r.q10) }}</td>
                  <td>{{ r.eligible ? pct(r.target_weight) : "非成分" }}</td>
                  <td>
                    {{ r.action
                    }}{{ r.quantity ? " " + Math.abs(r.quantity) + " 股" : "" }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p>
            模拟净值 {{ (account.nav_cents / 100).toFixed(2) }} {{settlement.currency}} · 已核验
            {{ account.matured }} 条 · 待到期 {{ account.pending }} 条 ·
            连续合格影子观察 {{ account.qualified_days }} 天
          </p>
          <p v-for="(event, i) in daily.events" :key="i">
            {{ event.symbol }}
            {{
              event.quantity
                ? event.quantity +
                  " 股，成交价 " +
                  (event.price_cents == null ? "待核验" : (event.price_cents / 100).toFixed(2)+" "+settlement.currency)
                : event.reason
            }}
          </p>
          <p v-if="account.frozen_reason" class="alert">
            已冻结 · {{ account.frozen_reason }}
          </p>
          <details v-else-if="editable">
            <summary>模拟账户风险控制</summary>
            <p>
              冻结会撤销该账户的在途委托，停止新增敞口并重置连续观察期。恢复需要独立风控复核。
            </p>
            <div class="row">
              <input
                v-model="reason"
                aria-label="冻结原因"
                maxlength="180"
                placeholder="填写冻结原因"
              />
              <button
                :disabled="busy || reason.trim().length < 2"
                @click="run('freeze')"
              >
                冻结模拟账户
              </button>
            </div>
          </details>
        </template>
        <p v-else-if="!id">
          首次训练完成并通过复算后，系统自动载入当期排名与模拟结果。
        </p>
      </template>
    </template>
    <template v-else-if="expanded && plan">
      <ModelNetwork v-if="editable" v-model="network"/>
      <p v-if="network">八周期训练需要 2100 个交易日和覆盖自动处理、训练、验证、回测与模拟风控的用途授权。</p>
      <p>
        绑定所选日线快照，首次立即训练。每增加 20
        个交易日再训练一次，收盘后预测，月末确定股数，下一交易日按开盘价模拟撮合。未获准入的模型只观察。
      </p>
      <p>
        起始快照 {{ seed || "请先选择已校验的快照" }} ·
        训练 {{epochs}} 轮，年度增量运营费 {{annualCost==null?"未登记":annualCost+" 美元"}}。可在控制面板的「模型训练」调整实验参数。绑定后保持同一标的池与账户历史。
      </p>
      <button v-if="editable" :disabled="busy || !seed || !Number.isInteger(epochs) || epochs<1 || epochs>50" @click="run('start')">
        启用自动模拟
      </button>
    </template>
  </section>
</template>
<style scoped>
.auto {
  
  overflow-wrap: anywhere;
}
.auto h2 {
  margin: 0;
}
.auto .row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.strip {
  display: grid;
  grid-template-columns: 1fr 1fr 1fr 2fr;
  gap: 12px;
  margin-top: 15px;
}
.strip b {
  display: block;
  margin-top: 4px;
  font-size: 15px;
}
.state {
  border-radius: 5px;
  font-size: 13px;
  padding: 5px 9px;
  color: #67f8ef;
  background: #114667;
}
.warn {
  color: #ffda89;
  background: #60472a85;
}
.auto input {
  min-width: 0;
  max-width: 100%;
}
.auto details {
  margin: 14px 0 0;
}
.auto p {
  font-size: 14px;
}
.auto hr {
  margin: 20px 0;
}
@media (max-width: 740px) {
  .strip {
    grid-template-columns: 1fr 1fr;
  }
}
</style>
