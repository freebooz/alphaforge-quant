<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  type Api,
  type Page,
  type Workbench,
  type Report,
  type GlobalRisk,
  type Account,
  roles,
  stages,
  pct,
  comparablePair,
} from "./research";
const props = defineProps<{
  api: Api;
  page: Page;
  bench: Workbench;
  report?: Report;
  risk?: GlobalRisk;
  controlPanel?: boolean;
}>();
const emit = defineEmits<{ changed: [] }>();
const account = ref<Account>(),
  reason = ref(""),
  error = ref(""),
  busy = ref(false);
const entry = computed(() =>
  props.bench.registry.find((e) => e.run_id === props.report?.run_id),
);
const canStop = computed(() =>
  props.controlPanel && ["dev", "research", "risk"].includes(props.bench.role),
);
const nextStage: Record<string, string> = {
  candidate: "validated",
  validated: "shadow",
  shadow: "paper",
};
const next = computed(() => nextStage[entry.value?.state || ""]);
let sequence = 0;
async function refreshAccount() {
  if (!props.report) return;
  const seq = ++sequence;
  try {
    const fresh = await props.api<Account>(
      "paper/" + props.report.run_id + "/forward",
    );
    if (seq === sequence) account.value = fresh;
  } catch (e) {
    if (seq === sequence) {
      error.value = String(e);
      account.value = undefined;
    }
  }
}
watch(() => props.bench, refreshAccount, { immediate: true });
const disabled = computed(() => busy.value || reason.value.trim().length < 2);
async function send(action: string, description: string) {
  if (disabled.value) return;
  const id = props.report?.run_id;
  let path = action,
    body: Record<string, string | number | undefined> = {
      reason: reason.value.trim(),
    };
  if (action.startsWith("risk/global/")) {
    if (!props.risk) return;
    body.version = props.risk.version;
  } else if (action.startsWith("risk/")) {
    if (!account.value?.initialized) return;
    body.version = account.value.version;
    body.run_id = id;
  } else {
    if (!entry.value) return;
    body.version = entry.value.version;
    path = "models/" + id + (action === "rollback" ? "/rollback" : "/review");
    if (action !== "rollback") body.target = action;
  }
  if (
    !confirm(
      "确认" +
        description +
        "？\n对象　" +
        (action.startsWith("risk/global/") ? "全部模拟账户" : id) +
        "\n原因　" +
        body.reason,
    )
  )
    return;
  error.value = "";
  busy.value = true;
  try {
    await props.api(path, { method: "POST", body: JSON.stringify(body) });
    reason.value = "";
  } catch (e) {
    error.value = String(e);
  } finally {
    emit("changed");
    await refreshAccount();
    busy.value = false;
  }
}
</script>
<template>
  <section class="card">
    <div class="top">
      <h2>{{ page === "risk" ? "全局风险与实验账户" : "策略审核记录" }}</h2>
      <span class="badge">{{ roles[bench.role] }}</span>
    </div>
    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <label
      v-if="
        page === 'risk' ? canStop : ['validator', 'risk'].includes(bench.role)
      "
      >操作原因　<input
        maxlength="180"
        minlength="2"
        v-model="reason"
        placeholder="填写原因后选择操作"
    /></label>
    <template v-if="page === 'risk'">
      <a v-if="!controlPanel" class="link" href="#/runtime?tab=risk">控制面板 · 风险控制</a>
      <h3>全局风险</h3>
      <p v-if="risk" :class="{ minus: risk.frozen }">
        {{ risk.frozen ? "全局已冻结" : "未触发紧急停止" }} · 版本
        {{ risk.version }} · {{ risk.reason }}
      </p>
      <p v-else class="alert">全局状态不可用。</p>
      <p>
        紧急停止会冻结模拟账户并撤销在途委托，持仓保留。解除冻结后需单独复核账户并重新授权交易。
      </p>
      <button
        class="halt"
        v-if="risk && !risk.frozen && canStop"
        :disabled="disabled"
        @click="send('risk/global/freeze', '全局紧急停止')"
      >
        全局紧急停止
      </button>
      <button
        v-if="controlPanel && risk?.frozen && bench.role === 'risk'"
        :disabled="disabled"
        @click="send('risk/global/resume', '解除全局冻结')"
      >
        解除全局冻结
      </button>
      <h3>所选实验账户</h3>
      <template v-if="account?.initialized">
        <p>
          {{ report?.run_id }} · 版本 {{ account.version }} ·
          {{ account.frozen_reason || "账户未冻结" }} · 最大回撤
          {{ pct(account.max_drawdown) }} · 连续亏损
          {{ account.loss_streak ?? "—" }} 日
        </p>
        <button
          class="halt"
          v-if="!account.frozen_reason && canStop"
          :disabled="disabled"
          @click="send('risk/freeze', '冻结所选账户并撤销在途委托')"
        >
          冻结所选账户
        </button>
        <button
          v-if="
            controlPanel && account.frozen_reason &&
            bench.role === 'risk' &&
            risk &&
            !risk.frozen
          "
          :disabled="disabled"
          @click="send('risk/resume', '恢复该模拟账户')"
        >
          恢复所选账户
        </button>
      </template>
      <p v-else>所选实验尚未建立可操作的实验账户。持续模拟账户单独核算。</p>
      <p>风险恢复仅限独立风控身份，冻结不会对持仓发起强制成交。</p>
    </template>
    <template v-else-if="report">
      <p>
        {{ report.run_id }} ·
        {{
          entry
            ? stages[entry.state] + " · 审核版本 " + entry.version
            : "未登记 · 仅回查"
        }}
        · {{ entry?.reason || report.gate.reason }}
      </p>
      <div class="facts">
        <span
          >账本<b>{{ report.reconciled ? "一致" : "异常" }}</b></span
        ><span
          >方向检查<b>{{
            report.diagnostics.direction_ok == null
              ? "未记录"
              : report.diagnostics.direction_ok
                ? "通过"
                : "未通过"
          }}</b></span
        ><span
          >超额区间下界<b>{{
            comparablePair(report.backtest)
              ? pct(report.interval.low)
              : "不可比较"
          }}</b></span
        ><span
          >合格影子日<b
            >{{ account?.qualified_days ?? "—" }} / {{ bench.required_days }}</b
          ></span
        >
      </div>
      <p v-for="r in report.competition?.blockers" :key="r" class="minus">
        {{ r }}
      </p>
      <p>
        独立验证员审核候选、影子观察及模拟准入。独立风控可隔离模型。审批过程检查账户和模型版本，历史回放不累计合格日。
      </p>
      <div class="row">
        <a href="#/profit" class="link">盈利能力验证</a
        ><a href="#/shadow" class="link">独立影子终检</a>
        <template v-if="entry && bench.role === 'validator'">
          <button
            v-if="next"
            :disabled="disabled"
            @click="send(next, '变更为' + stages[next])"
          >
            审核为{{ stages[next] }}
          </button>
          <button
            v-if="next || entry.state === 'paper'"
            :disabled="disabled"
            @click="send('rejected', '驳回策略')"
          >
            驳回策略
          </button>
        </template>
        <button
          v-if="entry && entry.state !== 'quarantined' && bench.role === 'risk'"
          class="halt"
          :disabled="disabled"
          @click="send('rollback', '隔离模型并冻结对应模拟账户')"
        >
          回退至隔离
        </button>
      </div>
    </template>
    <p v-else>暂无完成的实验。</p>
  </section>
</template>
<style scoped>
.halt {
  background: var(--danger);
  border: 1px solid #d97b7b;
  color: white;
}
</style>
