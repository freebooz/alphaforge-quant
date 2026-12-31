<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { ref, onMounted } from "vue";
type State = {
  initialized: boolean;
  managed?: boolean;
  forward_days: number;
  qualified_days: number;
  last_day: string;
  snapshot: string;
  pending: number;
  matured: number;
  nav_cents: number;
  cash_cents: number;
  frozen_reason: string;
};
const props = defineProps<{
  rid: string;
  sid: string;
  selected: string;
  editable:boolean;
  api: <T>(path: string, options?: RequestInit) => Promise<T>;
}>();
const emit=defineEmits<{updated:[]}>()
const busy = ref(false),
  error = ref(""),
  state = ref<State>();
async function refresh(update = false) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const path = "paper/" + props.rid;
    state.value = update
      ? await props.api<State>(path + "/sync", {
          method: "POST",
          body: JSON.stringify({
            snapshot_id: state.value?.initialized ? props.selected : props.sid,
          }),
        })
      : await props.api<State>(path + "/forward");
    if(update)emit("updated")
  } catch (e) {
    error.value = String(e);
  } finally {
    busy.value = false;
  }
}
onMounted(() => refresh());
</script>
<template>
  <section class="card">
    <div class="top">
      <h2>跨日模拟与到期核验</h2>
      <button class="plain" :disabled="busy" @click="refresh()">
        刷新账户
      </button>
    </div>
    <p v-if="error" class="alert">{{ error }}</p>
    <template v-if="state?.initialized">
      <p>
        数据截至 {{ state.last_day }} · 已登记前瞻 {{ state.forward_days }} 天 ·
        连续合格观察 {{ state.qualified_days }} 天 · 已核验
        {{ state.matured }} 条 · 待到期 {{ state.pending }} 条
      </p>
      <p>
        独立账户净值 {{ (state.nav_cents / 100).toFixed(2) }} {{marketInfo.currency}} · 现金
        {{ (state.cash_cents / 100).toFixed(2) }} {{marketInfo.currency}}
      </p>
      <p v-if="state.frozen_reason" class="alert">
        冻结原因 · {{ state.frozen_reason }}
      </p>
      <p v-if="state.managed">
        此账户由自动计划维护。请在「自动交易计划」查看当日记录或提交日线。
      </p>
      <p v-else>
        从「数据快照」选择包含相同历史记录的后续快照。历史补录不累计前瞻天数，冲突数据将冻结账户。
      </p>
      <button
        v-if="!state.managed && editable"
        :disabled="busy || !selected || state.snapshot === selected"
        @click="refresh(true)"
      >
        同步所选快照
      </button>
    </template>
    <template v-else-if="state">
      <p>
        从实验结束日建立独立账户，跟踪主模型和增量模型的未到期预测。未获准入的模型仅做观察。
      </p>
      <button v-if="editable" :disabled="busy" @click="refresh(true)">初始化观察账户</button>
    </template>
    <p v-else-if="busy">正在核对账户…</p>
  </section>
</template>
