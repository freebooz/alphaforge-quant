<script setup lang="ts">
import { ref, watch } from "vue";
import JobsTable from "./JobsTable.vue";
import {useActivity,changes} from "./workspaceActivity"
const {snapshot,status}=useActivity()
const sampleTone=(v:unknown)=>status.value!=='已连接'||v==null?'unknown':'info'
import AutonomousPanel from "./AutonomousPanel.vue";
import {
  type Api,
  type Page,
  type Workbench,
  type Ops,
  type Job,
  roles,
  pct,
  decimal,
  when,
} from "./research";
const props = defineProps<{
  api: Api;
  page: Page;
  bench: Workbench;
  ops?: Ops;
  jobs: Job[];
}>();
defineEmits<{ open: [id: string] }>();
const entries = ref<{ at_utc: string; job_id: string; action: string }[]>([]),
  error = ref(""),
  search = ref("");
watch(
  [() => props.bench,changes('evolution','simulation')],
  async (_,__,cleanup) => {
    if (props.page !== "audit") return;
    const request=new AbortController()
    cleanup(()=>request.abort())
    try {
      const rows=await props.api<typeof entries.value>("workbench/audit",{signal:request.signal});
      if(request.signal.aborted)return
      entries.value=rows
      error.value = "";
    } catch (e) {
      if(!request.signal.aborted)error.value = String(e);
    }
  },
  { immediate: true },
);
</script>
<template>
  <template v-if="page === 'resources'">
    <a href="#/runtime?tab=agents" class="link">控制面板 · 双 Agent 调度</a>
    <AutonomousPanel :api="api" :editable="false" :role="bench.role" />
  </template>
  <section class="card" v-if="page === 'resources'">
    <h2>执行资源 · {{ops?.collector==='rust'?'Rust 采集':'等待有效采样'}}</h2>
    <div class="facts">
      <span
        >逻辑核心<b>{{ ops?.cpu_count ?? "—" }}</b></span
      ><span
        >CPU 限额<b>{{ ops?.cpu_limit ?? "—" }}</b></span
      ><span
        >系统 CPU 利用率<b :data-emphasis="sampleTone(ops?.cpu_utilization)">{{ pct(ops?.cpu_utilization) }}</b></span
      ><span
        >进程 CPU / 核<b>{{ decimal(ops?.cpu_cores,2) }}</b></span
      ><span
        >系统可用内存 / MiB<b>{{ ops?.memory_free_mb ?? "—" }}</b></span
      ><span
        >进程驻留内存 / MiB<b>{{ ops?.memory_mb ?? "—" }}</b></span
      ><span
        >整卡 GPU 利用率<b :data-emphasis="sampleTone(ops?.gpu_utilization)">{{ pct(ops?.gpu_utilization) }}</b></span
      ><span
        >CUDA 训练<b :data-emphasis="sampleTone(ops?.gpu_available)==='unknown'?'unknown':ops?.gpu_available?'healthy':'caution'">{{
          ops?.gpu_available == null
            ? "未检测"
            : ops.gpu_available
              ? "可用"
              : "不可用"
        }}</b></span
      ><span
        >训练并发<b :data-emphasis="sampleTone(ops?.training_concurrency)">{{ ops?.training_concurrency ?? "—" }}</b></span
      ><span
        >训练超时 / 秒<b>{{ ops?.max_seconds ?? "—" }}</b></span
      >
    </div>
    <p v-if="ops?.gpu_name">{{ops.gpu_name}}<template v-if="ops.cuda"> · CUDA {{ops.cuda}}</template> · 可用显存 {{ops.gpu_free_mb??'—'}} / {{ops.gpu_total_mb??'—'}} MiB · 训练配置 {{ops.train_device}}</p>
    <p>
      后台任务租约 {{ bench.active_lease ? "已占用" : "空闲" }} · Worker 心跳
      {{ snapshot?.resources.time ? when(new Date(snapshot.resources.time*1000).toISOString()) : "未收到" }} ·
      容器内存限额 {{ ops?.container_memory_mb ?? "—" }} MiB · 训练内存上限
      {{ ops?.max_memory_mb ?? "—" }} MiB · 最低剩余磁盘
      {{ ops?.min_free_mb ?? "—" }} MiB
    </p>
    <h3>最近任务</h3>
    <JobsTable :jobs="jobs" @open="(id) => $emit('open', id)" />
  </section>
  <section class="card" v-if="page === 'audit'">
    <div class="top">
      <h2>当前身份 · {{ roles[bench.role] }}</h2>
      <input
        type="search"
        v-model.trim="search"
        aria-label="查找审计记录"
        placeholder="事件或对象编号"
      />
    </div>
    <p>
      实验审批需要独立验证员，回退与风险恢复需要独立风控。最近 100
      条审计事件仅展示时间、对象和操作。
    </p>
    <p v-if="error" class="alert">{{ error }}</p>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>本地时间</th>
            <th>对象编号</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(e, i) in entries.filter((x) =>
              (x.action + ' ' + x.job_id).includes(search),
            )"
            :key="i"
          >
            <td>{{ when(e.at_utc) }}</td>
            <td>{{ e.job_id }}</td>
            <td>{{ e.action }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
  <section class="card" v-if="page === 'settings'">
    <h2>运行环境</h2>
    <div class="facts">
      <span
        >API<b>{{ bench.version }}</b></span
      ><span
        >实验协议<b>{{ bench.protocol }}</b></span
      ><span
        >数据库<b>{{ bench.storage }}</b></span
      ><span
        >Python<b>{{ bench.python }}</b></span
      ><span
        >Rust 核心<b>{{ bench.rust ? "已加载" : "未加载" }}</b></span
      >
    </div>
    <p>
      实盘关闭 · {{ bench.role === "dev" ? "本机免登录" : "身份认证" }} ·
      影子验证要求 {{ bench.required_days }} 个合格日
    </p>
    <p>
      剩余磁盘 {{ bench.free_bytes==null?'—':(bench.free_bytes / 2 ** 30).toFixed(2) }} GiB · Worker 心跳
      {{ bench.worker_age == null ? "未收到" : bench.worker_age + " 秒前" }}
    </p>
    <h3>备份核验</h3>
    <p v-if="ops?.backup?.available">
      {{
        ops.backup.verified_at ? when(ops.backup.verified_at) : "时间未登记"
      }}
      · {{ ops.backup.runs ?? "—" }} 个实验
      <template v-if="ops.backup.backup_id"> · {{ ops.backup.snapshots ?? '—' }} 个快照 · 备份编号 {{ops.backup.backup_id}}。此处显示最近一次隔离恢复结果，未实时检查备份文件。</template>
    </p>
    <p v-else>当前环境未登记可核验备份。恢复须在独立目录或卷完成。</p>
    <div class="row">
      <a class="link" href="/health/ready" target="_blank" rel="noopener"
        >服务就绪检查</a
      ><a class="link" href="/health/live" target="_blank" rel="noopener"
        >进程检查</a
      ><a class="link" href="/docs" target="_blank" rel="noopener">接口文档</a>
    </div>
  </section>
</template>
