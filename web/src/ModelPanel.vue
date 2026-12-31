<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { useNumber, term, factorName } from "./display"
const numberOf = useNumber()
import { computed, ref } from "vue";
import {
  type Page,
  type Report,
  type Workbench,
  type Api,
  stages,
  decimal,
  names,
  pct,
  when,
} from "./research";
import Drawer from "./Drawer.vue";
import HorizonPanel from "./HorizonPanel.vue";
import StabilityPanel from "./StabilityPanel.vue";
import HistoricalPlot from "./HistoricalPlot.vue";
const props = defineProps<{
  report: Report;
  page: Page;
  bench: Workbench;
  api: Api;
}>();
const version = computed(() =>
  props.bench.registry.find((v) => v.run_id === props.report.run_id),
);
const test = computed(() => props.report.competition);
const followup = computed(() => test.value?.followup);
const phases = { backtest: "滚动回测", paper: "历史模拟" };
const factors = computed(() =>
  props.report.protocol.names?.map((name) => ({
    name,
    stats: test.value?.factors?.find((f) => f.name === name),
  })),
);
const window = ref("models"),
  focus = ref(""),
  search = ref("");
const variants = computed(() => {
  const c = test.value;
  return window.value === "paper"
    ? c?.paper
    : window.value === "models"
      ? c?.models
      : c?.regimes?.[window.value];
});
const regime: Record<string, string> = {
  up: "上涨",
  down: "下跌",
  high_vol: "高波动",
};
const detail = computed(() => variants.value?.[focus.value]);
const curveFold = ref(0);
const objective = ref(-1);
const loss = computed(() => {
  const fold = props.report.models[curveFold.value];
  const epochs = fold?.training_loss;
  if (!epochs?.length) return;
  const metric = (values: number[]) =>
    objective.value === -1
      ? values.reduce((a, b) => a + b, 0) / values.length
      : values[objective.value];
  const best = epochs.find((row) => row.epoch === fold.best_epoch);
  return {
    labels: epochs.map((row) => '第 ' + row.epoch + ' 轮'),
    series: {
      训练损失: epochs.map((row) => metric(row.training)),
      验证损失: epochs.map((row) => metric(row.validation)),
    },
    best: fold.best_epoch,
    lr: best?.lr,
    validation: best && metric(best.validation),
  };
});
</script>
<template>
  <section class="card" v-if="page === 'factors'">
    <div class="top">
      <h2>输入因子与分布漂移</h2>
      <input
        aria-label="筛选因子"
        type="search"
        v-model.trim="search"
        placeholder="筛选因子名称"
      />
    </div>
    <p>
      特征顺序来自封存协议。各折的 PSI（群体稳定性指数） 比较训练期与预测期分布。{{
        test
          ? "选用列来自训练集筛选，IC 及衰减按样本外记录计算。"
          : "旧实验未登记因子筛选和衰减检验。"
      }}
    </p>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>因子</th>
            <th>筛选</th>
            <th>冗余参照</th>
            <th>IC（信息系数）</th>
            <th>Rank IC（秩信息系数）</th>
            <th>稳定度</th>
            <th>高低组差</th>
            <th v-for="m in report.models" :key="m.model">{{ term(m.model) }} PSI（群体稳定性指数）</th>
            <th v-for="n in [1, 5, 10, 20, 60]" :key="n">{{ n }} 日 Rank IC（秩信息系数）</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="f in factors?.filter((f) =>
              factorName(f.name).toLowerCase().includes(search.toLowerCase()),
            )"
            :key="f.name"
          >
            <td>{{ factorName(f.name) }}</td>
            <td>{{ !f.stats ? "—" : f.stats.selected ? "保留" : "排除" }}</td>
            <td>{{ factorName(f.stats?.redundant_with) }}</td>
            <td class="af-number">{{ decimal(f.stats?.ic) }}</td>
            <td class="af-number">{{ decimal(f.stats?.rank_ic) }}</td>
            <td class="af-number">{{ pct(f.stats?.stability) }}</td>
            <td class="af-number">{{ pct(f.stats?.long_short) }}</td>
            <td v-for="m in report.models" :key="m.model">
              {{ decimal(m.psi?.[f.name]) }}
            </td>
            <td v-for="n in [1, 5, 10, 20, 60]" :key="n">
              {{ decimal(f.stats?.decay?.[n]) }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
  <section class="card" v-if="page === 'models'">
    <div class="kpi-row" aria-label="模型版本状态">
      <div v-for="s in ['candidate','validated','shadow','paper','rejected','quarantined']" :key="s">
        <small>{{stages[s]||s}}</small><strong>{{bench.registry.filter(r=>r.state===s).length}}</strong>
        <small>当前版本列表</small>
      </div>
    </div>
    <div class="top">
      <h2>{{ report.protocol.version }}</h2>
      <span class="badge">{{
        version ? stages[version.state] : "历史只读"
      }}</span>
    </div>
    <p>
      实验 <span :title="report.run_id">{{ numberOf(report.run_id) }}</span> · 父实验
      {{ report.protocol.parent_run ? numberOf(report.protocol.parent_run) : "无" }} · 随机种子
      {{ report.protocol.seed ?? "未登记" }}
    </p>
    <p>
      特征窗口 {{ report.protocol.window }} 日 · 预测周期
      {{ report.protocol.horizon }} 日 · 训练上限
      {{ report.protocol.epochs }} 轮 · {{ term(report.protocol.core) }}
    </p>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>版本</th>
            <th>父版本</th>
            <th>参数数</th>
            <th>最佳轮次</th>
            <th>重载一致</th>
            <th>概率校准</th>
            <th>训练样本</th>
            <th>测试样本</th>
            <th>新增日</th>
            <th>回放日</th>
            <th>训练设备</th><th>混合精度</th><th>峰值显存 MiB</th><th>训练秒数</th><th>批推理秒数</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="m in report.models" :key="m.model">
            <td>{{ term(m.model) }}</td>
            <td>{{ m.parent ? term(m.parent) : '独立拟合' }}</td>
            <td>{{ m.parameters.toLocaleString() }}</td>
            <td>{{ m.best_epoch }}</td>
            <td>
              {{ m.reload_match == null ? "—" : m.reload_match ? "是" : "否" }}
            </td>
            <td>{{ m.calibrated ? "已拟合" : "未拟合" }}</td>
            <td>{{ m.samples?.train ?? "—" }}</td>
            <td>{{ m.samples?.test ?? "—" }}</td>
            <td>{{ m.update?.recent ?? "—" }}</td>
            <td>{{ m.update?.replay ?? "—" }}</td>
            <td :title="m.resources?.fallback">{{ m.resources?.gpu && m.resources.device==='cuda' ? m.resources.gpu : term(m.resources?.device) }}</td>
            <td>{{m.resources ? (m.resources.amp ? "开启" : "关闭") : "—"}}</td>
            <td>{{m.resources?.peak_gpu_mb ?? "—"}}</td><td class="af-number">{{decimal(m.fit_seconds)}}</td><td class="af-number">{{decimal(m.predict_seconds)}}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <section v-if="loss" aria-label="训练损失复核">
      <div class="top">
        <h3>训练与验证损失</h3>
        <div class="row">
          <label>训练版本 <select v-model="curveFold">
            <option v-for="(m,i) in report.models" :key="m.model" :value="i"
              :disabled="!m.training_loss?.length">{{ term(m.model) }}</option>
          </select></label>
          <label>目标 <select v-model="objective">
            <option :value="-1">四项平均</option>
            <option v-for="(label,i) in ['涨跌方向','收益','横截面排序','下行风险']"
              :key="label" :value="i">{{ label }}</option>
          </select></label>
        </div>
      </div>
      <HistoricalPlot :days="loss.labels" :series="loss.series" label="逐轮训练与验证损失" :precision="5"/>
      <p>按四项平均验证损失选取第 {{ loss.best }} 轮 · 所选目标验证损失 {{ decimal(loss.validation, 5) }} · 学习率 {{ decimal(loss.lr, 6) }}</p>
    </section>
    <p v-if="test">
      增量候选{{
        test.incremental_eligible ? "通过增量检验，仍需独立审批" : "未通过检验"
      }}。<span
        v-for="(ok, k) in test.incremental_checks"
        :key="k"
        :class="ok ? 'plus' : 'minus'"
        >{{ term(k) }} {{ ok ? "通过" : "未通过" }}　</span
      >
    </p>
    <small>代码 SHA-256（安全散列摘要）　{{ report.protocol.source_sha256 || "未登记" }}</small>
    <template v-if="followup">
      <h3>
        条件分布补充对照 ·
        {{
          followup.state === "rejected"
            ? "未通过"
            : followup.state === "research"
              ? "研究观察"
              : followup.state
        }}
      </h3>
      <p>
        主实验未通过后触发。已见样本，仅供复核，无晋升资格。相对方向指能否跑赢
        {{marketInfo.benchmark}}。
      </p>
      <div class="scroll">
        <table data-testid="followup">
          <thead>
            <tr>
              <th>阶段</th>
              <th>绝对方向准确率</th>
              <th>绝对方向 AUC（曲线下面积）</th>
              <th>绝对方向 MCC</th>
              <th>相对方向准确率</th>
              <th>相对方向 AUC（曲线下面积）</th>
              <th>相对方向 MCC</th>
              <th>条件组合净收益</th>
              <th>条件组合回撤</th>
              <th>等权净收益</th>
              <th>等权回撤</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(name, key) in phases" :key="key">
              <td>{{ name }}</td>
              <template
                v-for="v in [followup[key].absolute, followup[key].relative]"
              >
                <td class="af-number">
                  {{ pct(v.accuracy) }}{{ v.degenerate ? " · 退化" : "" }}
                </td>
                <td class="af-number">{{ decimal(v.auc) }}</td>
                <td class="af-number">{{ decimal(v.mcc) }}</td>
              </template>
              <template
                v-for="book in [followup[key].conditional, followup[key].equal]"
              >
                <td class="af-number">
                  {{ pct(book.net_return)
                  }}{{
                    book.frozen
                      ? " · 冻结"
                      : book.trades === 0
                        ? " · 无成交"
                        : ""
                  }}
                </td>
                <td class="af-number">{{ pct(book.max_drawdown) }}</td>
              </template>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-for="reason in followup.blockers" :key="reason">{{ reason }}</p>
    </template>
  </section>
  <StabilityPanel v-if="page==='models'" :api="api"/>
  <HorizonPanel v-if="page==='forecast' && report.protocol.learning" :api="api" :report="report"/>
  <section class="card" v-if="page === 'forecast'">
    <div class="top">
      <h2>方向与排序对照</h2>
      <select v-if="test" aria-label="评估区间" v-model="window">
        <option value="models">滚动回测</option>
        <option value="paper">历史模拟</option>
        <option v-for="(_, k) in test.regimes" :key="k" :value="k">
          市场状态 · {{ regime[k] || k }}
        </option>
      </select>
    </div>
    <div class="facts">
      <span
        >回测成熟样本<b>{{
          report.diagnostics.count.toLocaleString()
        }}</b></span
      ><span
        >回测多数类基线<b>{{
          pct(report.diagnostics.majority_accuracy)
        }}</b></span
      ><span
        >回测方向准确率<b>{{ pct(report.diagnostics.hit_rate) }}</b></span
      ><span
        >回测预测上涨<b>{{
          pct(report.diagnostics.predicted_up_share)
        }}</b></span
      ><span
        >封存时待到期<b>{{ report.pending }}</b></span
      >
    </div>
    <template v-if="variants">
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>模型</th>
              <th>检验</th>
              <th>成熟样本</th>
              <th>预测上涨</th>
              <th>实际上涨</th>
              <th>准确率</th>
              <th>平衡准确率</th>
              <th>MCC（马修斯相关系数）</th>
              <th>ROC-AUC（受试者工作特征曲线下面积）</th>
              <th>PR-AUC（精确率召回率曲线下面积）</th>
              <th>Brier（布里尔分数）</th>
              <th>Log Loss（对数损失）</th>
              <th>MAE（平均绝对误差）</th>
              <th>RMSE（均方根误差）</th>
              <th>IC（信息系数）</th>
              <th>Rank IC（秩信息系数）</th>
              <th>ICIR（信息系数信息比率）</th>
              <th>精确率</th>
              <th>召回率</th>
              <th>F1（精确率与召回率调和平均）</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(m, k) in variants" :key="k">
              <td>
                <button class="link" @click="focus = k">
                  {{ term(k)===k ? names[k] || k : term(k) }} · 校准
                </button>
              </td>
              <td :class="{ minus: m.degenerate }">
                {{ m.degenerate ? "退化" : "未见退化" }}
              </td>
              <td>{{ m.count }}</td>
              <td class="af-number">{{ pct(m.predicted_up_share) }}</td>
              <td class="af-number">{{ pct(m.up_share) }}</td>
              <td class="af-number">{{ pct(m.accuracy) }}</td>
              <td class="af-number">{{ pct(m.balanced_accuracy) }}</td>
              <td class="af-number">{{ decimal(m.mcc) }}</td>
              <td class="af-number">{{ decimal(m.auc) }}</td>
              <td class="af-number">{{ decimal(m.pr_auc) }}</td>
              <td class="af-number">{{ decimal(m.brier) }}</td>
              <td class="af-number">{{ decimal(m.logloss) }}</td>
              <td class="af-number">{{ pct(m.mae) }}</td>
              <td class="af-number">{{ pct(m.rmse) }}</td>
              <td class="af-number">{{ decimal(m.ic) }}</td>
              <td class="af-number">{{ decimal(m.rank_ic) }}</td>
              <td class="af-number">{{ decimal(m.icir) }}</td>
              <td class="af-number">{{ pct(m.precision) }}</td>
              <td class="af-number">{{ pct(m.recall) }}</td>
              <td class="af-number">{{ decimal(m.f1) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <Drawer
        v-if="detail"
        :title="(term(focus)===focus ? names[focus] || focus : term(focus)) + ' · 概率校准'"
        @close="focus = ''"
      >
        <p :class="{ minus: detail.degenerate }">
          {{ detail.reasons.join("、") || "未命中退化规则" }} · 概率标准差
          {{ decimal(detail.probability_std) }} · 校准误差 {{ pct(detail.ece) }}
        </p>
        <p>
          低、中、高三组平均收益
          {{ detail.groups?.map((x) => pct(x)).join(" / ") }} · 高低组差
          {{ pct(detail.long_short) }}
        </p>
        <svg
          viewBox="0 0 260 146"
          role="img"
          aria-label="校准曲线，横轴预测上涨概率，纵轴实际上涨比例，虚线为完美校准"
        >
          <path d="M20 8 V125 H250" fill="none" stroke="#8eb6db" />
          <path d="M20 125 L250 8" stroke="#859dc3" stroke-dasharray="4 4" />
          <path
            :d="
              detail.calibration
                .map(
                  (v, i) =>
                    (i ? 'L' : 'M') +
                    (20 + (v.probability || 0) * 230) +
                    ' ' +
                    (125 - (v.observed || 0) * 117),
                )
                .join(' ')
            "
            fill="none"
            stroke="#53d6ff"
          />
          <circle
            v-for="(v, i) in detail.calibration"
            :key="i"
            :cx="20 + (v.probability || 0) * 230"
            :cy="125 - (v.observed || 0) * 117"
            r="2.5"
            fill="#50e8dc"
          />
          <text x="108" y="140">预测上涨概率</text>
          <text x="11" y="86" transform="rotate(-90 11 86)">实际上涨比例</text>
        </svg>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th>分箱样本数</th>
                <th>平均预测概率</th>
                <th>实际上涨比例</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(v, i) in detail.calibration" :key="i">
                <td>{{ v.count }}</td>
                <td class="af-number">{{ pct(v.probability) }}</td>
                <td class="af-number">{{ pct(v.observed) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </Drawer>
    </template>
    <p v-else>旧实验未登记独立方向模型，保留每折原有结果。</p>
    <h3>逐折诊断</h3>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>折次</th>
            <th>预测上涨</th>
            <th>实际上涨</th>
            <th>方向准确率</th>
            <th>平衡准确率</th>
            <th>AUC（曲线下面积）</th>
            <th>Brier（布里尔分数）</th>
            <th>融合 Rank IC（秩信息系数）</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="m in report.models" :key="m.model">
            <td>{{ term(m.model) }}</td>
            <td class="af-number">{{ pct(m.diagnostics?.predicted_up_share) }}</td>
            <td class="af-number">{{ pct(m.diagnostics?.up_share) }}</td>
            <td class="af-number">{{ pct(m.diagnostics?.hit_rate) }}</td>
            <td class="af-number">{{ pct(m.diagnostics?.balanced_accuracy) }}</td>
            <td class="af-number">{{ decimal(m.diagnostics?.auc) }}</td>
            <td class="af-number">{{ decimal(m.diagnostics?.brier) }}</td>
            <td class="af-number">{{ decimal(m.diagnostics?.rank_ic?.ensemble) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
  <section class="card" v-if="page === 'samples' && test?.horizons">
    <div class="kpi-row" v-if="report.coverage" aria-label="样本与标签概况">
      <div><small>全期样本格数</small><strong>{{report.coverage.total_cells}}</strong></div>
      <div><small>符合资格</small><strong>{{report.coverage.eligible_cells}}</strong></div>
      <div><small>排除比例</small><strong>{{report.coverage.total_cells?pct(report.coverage.excluded_cells/report.coverage.total_cells):'—'}}</strong></div>
      <div><small>20 日样本外成熟</small><strong>{{report.coverage.mature_oos}}</strong></div>
      <div><small>样本外决策日</small><strong>{{report.coverage.oos_dates??'—'}}</strong></div>
      <div><small>成分不足日数</small><strong>{{report.coverage.insufficient_days??'—'}}</strong></div>
    </div>
    <h2>预测周期与标签误差</h2>
    <small>已成熟、待成熟含冻结主模型与增量回放记录。类别分布及误差仅统计滚动样本外。</small>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>周期</th>
            <th>已成熟</th><th>待成熟</th><th>上涨 / 震荡 / 下跌</th>
            <th>收益 MAE（平均绝对误差）</th>
            <th>超额 MAE（平均绝对误差）</th>
            <th>Rank IC（秩信息系数）</th>
            <th>三分类准确率</th>
            <th>波动 MAE（平均绝对误差）</th>
            <th>回撤 MAE（平均绝对误差）</th>
            <th>成本后 MAE（平均绝对误差）</th>
            <th>区间覆盖率</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(v, k) in test.horizons" :key="k">
            <td>{{ k }} 日</td>
            <td>{{report.paths?.[k]?.mature??'—'}}</td><td>{{report.paths?.[k]?.pending??'—'}}</td>
            <td>{{v.three_counts?[1,0,-1].map(n=>v.three_counts?.[n]??0).join(' / '):'—'}}</td>
            <td class="af-number">{{ pct(v.mae) }}</td>
            <td class="af-number">{{ pct(v.excess_mae) }}</td>
            <td class="af-number">{{ decimal(v.rank_ic) }}</td>
            <td class="af-number">{{ pct(v.three_accuracy) }}</td>
            <td class="af-number">{{ pct(v.volatility_mae) }}</td>
            <td class="af-number">{{ pct(v.drawdown_mae) }}</td>
            <td class="af-number">{{ pct(v.net_mae) }}</td>
            <td class="af-number">{{ pct(v.coverage) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
  <section class="card" v-if="page === 'jobs'">
    <h2>已选实验</h2>
    <p>
      <span :title="report.run_id">{{ numberOf(report.run_id) }}</span> · {{ when(report.finished) }} 完成 · 用时
      {{ report.runtime_seconds }} 秒
    </p>
    <a href="#/models" class="link">查看模型参数和重载记录</a>
  </section>
</template>
<style scoped>
svg {
  width: 100%;
  max-height: 250px;
}
text {
  fill: var(--sub);
  font-size: 9px;
}
</style>
