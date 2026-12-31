<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { term } from "./display"
import { ref, onMounted, computed } from "vue";
import {
  type Api,
  type Evidence,
  type Refusal,
  type Report,
  type Page,
  pct,
  pp,
  money,
  names,
  decimal,
} from "./research";
import TradeTrace from "./TradeTrace.vue";
type TrialSummary = {
  family: string;
  attempts: number;
  legacy_jobs: number;
  budget: number;
  states: Record<string, number>;
};
type Review = {
  qualified: number;
  required: number;
  sealed?: boolean;
  plan?: { first_day: string; last_day: string };
  reason: string;
  periods?: number;
};
const review = ref<Review>();
type CostCoverage = {
  start: string;
  end: string;
  months: number;
  complete: boolean;
  verified_months: Record<string, number>;
};
type CostReport = CostCoverage & {
  annual_cost_usd: number | null;
  historical?: {
    costs: CostCoverage;
    capital_usd: Record<string, {
      before_operations_excess_cents: number;
      after_operations_excess_cents: number | null;
    }>;
  };
};
const operating = ref<CostReport>();
const costLabels: Record<string, string> = {
  market_data: "行情订阅",
  server: "服务器",
  training: "训练资源",
};
function amount(cents?: number | null) {
  return cents == null ? "未核定" : money(cents / 100);
}
const titles: Record<string, string> = {
  capacity_half: "容量减半",
  open_gap_100bp: "开盘价上移 1%",
  one_session_late: "延迟一交易日",
};

const props = defineProps<{
  api: Api;
  report: Report;
  evidence: Evidence;
  page: Page;
}>();
const trials = ref<TrialSummary>(),
  detail = ref<Refusal>(),
  error = ref("");
const robust = computed(() => props.report.competition?.robustness);
async function load() {
  error.value = "";
  try {
    if (props.page === "profit")
      operating.value = await props.api<CostReport>(
        "research/operating-costs?run=" + props.report.run_id,
      );
    if (["jobs", "samples"].includes(props.page))
      trials.value = await props.api<TrialSummary>("research/trials");
    if (props.page === "shadow" && props.report.validation)
      review.value = await props.api<Review>(
        "paper/" + props.report.run_id + "/review",
      );
  } catch (e) {
    error.value = String(e);
  }
}
onMounted(load);
</script>
<template>
  <p class="alert" v-if="error">
    {{ error }} <button @click="load">重试</button>
  </p>
  <section class="card" data-testid="validation">
    <template v-if="page === 'samples' || page === 'jobs'">
      <div class="top">
        <h2>训练与切分</h2>
        <button class="plain" @click="load">刷新登记</button>
      </div>
      <p v-if="trials">
        研究族 {{ trials.family }} · 尝试 {{ trials.attempts }} /
        {{ trials.budget }} 次 · 旧协议任务
        {{
          trials.legacy_jobs
        }}
        次。滚动回放仅作研究，超出预算的试验不具备晋升资格。
      </p>
      <div class="scroll" v-if="evidence">
        <table>
          <thead>
            <tr>
              <th>模型</th>
              <th>父版本</th>
              <th>训练日期</th>
              <th>验证日期</th>
              <th>概率校准</th>
              <th>样本外日期</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="m in evidence.models" :key="m.model">
              <td>{{ term(m.model) }}</td>
              <td>{{ m.parent ? term(m.parent) : "独立拟合" }}</td>
              <td
                v-for="key in ['train', 'valid', 'calibrate', 'test']"
                :key="key"
              >
                {{ m.boundaries[key]?.slice(0, 2).join(" 至 ") }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <template v-if="report?.coverage">
        <p>
          当日有效成分 {{ report.coverage.eligible_cells.toLocaleString() }} /
          {{ report.coverage.total_cells.toLocaleString() }}，排除
          {{
            report.coverage.excluded_cells.toLocaleString()
          }}
          条非成分记录。样本外有效成熟标签
          {{ report.coverage.mature_oos.toLocaleString() }} 条。
        </p>
        <p v-for="m in report.models.filter((x) => x.update)" :key="m.model">
          新增 {{ m.update?.recent }} 个成熟决策日，回放
          {{ m.update?.replay }} 日。最后消费日期
          {{ m.update?.last_consumed }}。神经网络微调，优化器重置，树模型重训。
        </p>
      </template>
    </template>
    <template v-else-if="page === 'profit'">
      <h2>成本、风险与模型增益</h2>
      <section v-if="operating" data-testid="operating" aria-label="运营成本台账">
        <h3>运营成本台账</h3>
        <p>最近 12 个完整月份 · {{ operating.start }} 至 {{ operating.end }}</p>
        <div class="facts">
          <span v-for="(label, code) in costLabels" :key="code">
            {{ label }}<b>{{ operating.verified_months[code] }} / {{ operating.months }} 月</b>
          </span>
          <span>年度增量成本 / USD<b>{{ operating.annual_cost_usd == null ? "未核定" : money(operating.annual_cost_usd) }}</b></span>
        </div>
        <p v-if="!operating.complete">仍缺月度凭据，暂不能核定年度增量成本或登记新的独立影子窗口。</p>
      </section>
      <template v-if="report?.validation">
        <p>
          计划仓位 {{ pct(report.protocol.target_exposure) }}，总敞口上限
          {{
            pct(report.protocol.gross_budget)
          }}。融合与等权按相同费率重新撮合。
        </p>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th>成本</th>
                <th>融合收益</th>
                <th>等权收益</th>
                <th>相差（百分点）</th>
                <th>融合拒单</th>
                <th>检验</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(g, m) in report.validation.costs" :key="m">
                <td>{{ m }} 倍</td>
                <td class="af-number">{{ pct(g.strategies.ensemble.metrics.net_return) }}</td>
                <td class="af-number">{{ pct(g.strategies.equal.metrics.net_return) }}</td>
                <td class="af-number">{{ pp(g.excess) }}</td>
                <td>{{ g.strategies.ensemble.metrics.rejects }}</td>
                <td>
                  {{
                    !g.comparable
                      ? "冻结或无成交"
                      : m === "0"
                        ? "仅作对照"
                        : g.passed
                          ? "通过"
                          : "未通过"
                  }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p>
          研究族校正区间 {{ pct(report.validation.adjusted_interval.low) }} 至
          {{ pct(report.validation.adjusted_interval.high) }}，月末成熟决策
          {{ report.validation.mature_decisions }} 次。
        </p>
        <div class="facts" v-if="report.validation.execution">
          <span
            v-for="(scenario, code) in report.validation.execution"
            :key="code"
            >{{ titles[code] || code }} · 对等权
            <b>{{
              scenario.comparable
                ? pp(scenario.excess) + " 个百分点"
                : "不可比较"
            }}</b>
          </span>
        </div>
        <p v-if="report.validation.operational_costs_included">
          按每年
          {{ report.validation.annual_cost_usd }} 美元另扣运营费，融合收益
          {{ pct(report.validation.after_operations_return) }}，相对等权
          {{ pp(report.validation.after_operations_excess) }} 个百分点。按 252
          个交易日折算。
        </p>
        <p v-else>本次未登记增量运营费，不能据此判断全成本盈利。</p>
        <p>
          历史模拟 · 全量 {{ pct(report.validation.evolution.full) }}，增量
          {{ pct(report.validation.evolution.incremental) }}，增量相对全量
          {{
            pp(report.validation.evolution.difference)
          }}
          个百分点。无自动晋升。
        </p>
        <p
          v-for="reason in report.validation.blockers"
          :key="reason"
          class="minus"
        >
          {{ reason }}
        </p>

        <p
          class="minus"
          v-for="reason in report.competition?.blockers"
          :key="reason"
        >
          {{ reason }}
        </p>
        <template v-if="robust">
          <h3>多重检验与策略容量</h3>
          <p>
            折减夏普概率 {{ pct(robust.dsr) }} · 回测过拟合概率
            {{ pct(robust.pbo) }}。容量按登记资金、成交量、价差和冲击情景重跑。
          </p>
          <p v-if="operating?.historical">
            同期账单按 {{ operating.historical.costs.start }} 至 {{ operating.historical.costs.end }} 核对。
            领先额为融合与等权的期末差额，已含交易成本。
            {{ operating.historical.costs.complete ? "净增益已另扣同期增量运营费。" : "同期凭据不全，实际净增益未核定。" }}
          </p>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>资金 / {{marketInfo.currency}}</th>
                  <th>成交量上限</th>
                  <th>价差 / bp</th>
                  <th>冲击 / bp</th>
                  <th>融合收益</th>
                  <th>等权收益</th>
                  <th>运营费前领先额 / {{marketInfo.currency}}</th>
                  <th>扣费后净增益 / USD</th>
                  <th>容量检查</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(r, k) in robust.capacity" :key="k">
                  <td class="af-number">{{ money(Number(k)) }}</td>
                  <td class="af-number">{{ decimal((r.participation ?? 0) * 100, 3) }}%</td>
                  <td>{{ r.spread_bp }}</td>
                  <td>{{ r.impact_bp }}</td>
                  <td class="af-number">{{ pct(r.strategies.ensemble.net_return) }}</td>
                  <td class="af-number">{{ pct(r.strategies.equal.net_return) }}</td>
                  <td class="af-number">{{ amount(operating?.historical?.capital_usd[k]?.before_operations_excess_cents) }}</td>
                  <td class="af-number">{{ amount(operating?.historical?.capital_usd[k]?.after_operations_excess_cents) }}</td>
                  <td>{{ r.passed ? "是" : "否" }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <h3>策略风险与运营成本假设</h3>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th>策略</th>
                  <th>日胜率</th>
                  <th>日均收益</th>
                  <th>盈亏比</th>
                  <th>盈利因子</th>
                  <th>连续亏损</th>
                  <th>信息比率</th>
                  <th>尾部均损</th>
                  <th>成本占比</th>
                  <th>平均敞口</th>
                  <th>最大敞口</th>
                  <th>年费 $600 后</th>
                  <th>年费 $2,400 后</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(r, k) in robust.metrics" :key="k">
                  <td>{{ names[k] || k }}</td>
                  <td class="af-number">{{ pct(r.win_rate) }}</td>
                  <td class="af-number">{{ pct(r.expected_daily) }}</td>
                  <td class="af-number">{{ decimal(r.payoff) }}</td>
                  <td class="af-number">{{ decimal(r.profit_factor) }}</td>
                  <td>{{ r.longest_loss }}</td>
                  <td class="af-number">{{ decimal(r.information_ratio) }}</td>
                  <td class="af-number">{{ pct(r.expected_shortfall) }}</td>
                  <td class="af-number">{{ pct(r.cost_fraction) }}</td>
                  <td class="af-number">{{ pct(r.mean_exposure) }}</td>
                  <td class="af-number">{{ pct(r.max_exposure) }}</td>
                  <td class="af-number">{{ pct(r.operating_scenarios?.["600"]) }}</td>
                  <td class="af-number">{{ pct(r.operating_scenarios?.["2400"]) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="robust.attribution">
            回测收益归因系数（描述性估计）　<span
              v-for="(v, k) in robust.attribution"
              :key="k"
              >{{ names[k] || k }} {{ decimal(v) }}　</span
            >
          </p>
        </template>
      </template>
      <p v-else>此实验尚无新版对称成本报告。旧实验保留原有结论。</p>
    </template>
    <template v-else-if="page === 'shadow'">
      <div class="top">
        <h2>独立影子终检</h2>
        <button class="plain" @click="load">重新核对</button>
      </div>
      <template v-if="report.validation">
        <p v-if="review">
          合格交易日 {{ review.qualified }} / {{ review.required }} ·
          {{
            review.sealed ? "已封存" : review.plan ? "观察中" : "尚未登记窗口"
          }}
          · {{ review.reason }}
        </p>
        <p v-if="review?.plan">
          冻结窗口 {{ review.plan.first_day }} 至
          {{ review.plan.last_day }}，成熟且互不重叠的持有期
          {{ review.periods ?? "待核验" }}。
        </p>
        <small
          >历史模拟不能代替独立终检。仅使用冻结版本登记后的连续合格影子交易日。</small
        >
      </template>
      <p v-else>此实验未登记独立终检，保留原有结论。</p>
    </template>
    <template v-else-if="evidence && report">
      <h2>历史模拟期末账本</h2>
      <p>
        现金 {{ money(evidence.cash) }} {{marketInfo.currency}} ·
        {{ evidence.ledger_ok ? "账本一致" : "需核对" }}。持续账户另见模拟账户。
      </p>
      <div class="row">
        <b v-for="(q, k) in evidence.positions" :key="k">{{ k }}　{{ q }} 股</b>
      </div>
      <h3>滚动回测拒单 · {{ evidence.rejected.length }} 笔</h3>
      <div v-for="(r, i) in evidence.rejected" :key="i" class="row rejected">
        <span>{{ r.day }}　{{ r.symbol || "组合" }}　{{ r.reason }}</span
        ><button class="plain" @click="detail = r">查看输入</button>
      </div>
      <TradeTrace
        v-if="detail"
        :rid="report.run_id"
        :api="api"
        :fallback="evidence.instruments[0]"
        :event="detail"
        @close="detail = undefined"
      />
    </template>
    <p v-else>暂无可用实验结果。</p>
  </section>
</template>
<style scoped>
.module-nav {
  margin-bottom: 18px;
  gap: 10px;
}
.module-nav .row {
  gap: 8px;
}
.rejected {
  padding: 8px 0;
  border-top: 1px solid var(--line);
  justify-content: space-between;
}
.card {
  overflow-wrap: anywhere;
}
</style>
