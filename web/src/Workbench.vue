<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { timeNo } from "./display"
import { ref, onMounted, computed, watch } from "vue";
import {onKpi} from './workspaceActivity'
import DataBrowser from './DataBrowser.vue'
import SnapshotTools from './SnapshotTools.vue'
import MarketInventory from './MarketInventory.vue'
import DataStatus from './DataStatus.vue'
import CenterGovernance from './CenterGovernance.vue'
import {dataLink,quoteLink,issueText,params} from './dataNav'
import MarketData from "./MarketData.vue";
import CollectionCenter from "./CollectionCenter.vue";
import Quotes from "./Quotes.vue";
import EquityArchive from "./EquityArchive.vue";
import ReviewSeries from "./ReviewSeries.vue";
import DynamicPools from "./DynamicPools.vue";
import {
  type Api,
  type Snapshot,
  type Archive,
  type Report,
  type Page,
} from "./research";
defineOptions({ name: "DataWorkbench" });
const props = defineProps<{
  api: Api;
  selected: string;
  archive?: Archive;
  report?: Report;
  page: Page;
  tab:string;
  scope:string;
  browseId:string;
  editable: boolean;
}>();
const emit = defineEmits<{ select: [id: string, created?: string]; create: [] }>();
const list = ref<Snapshot[]>([]),
  issues = ref<{ id: string; error: string }[]>([]);
const source = ref(""),
  consent = ref(false),
  file = ref<File>(),
  error = ref(""),
  note = ref(""),
  busy = ref(false);

const loaded=ref(false)
const asof=params().get('at')
async function load() {
  error.value = "";
  try {
    const [arr, alerts] = await Promise.all([
      ["browser","market","snapshots","sources"].includes(props.page)||props.page==="prices"&&!["live","events"].includes(props.tab)
        ? props.api<Snapshot[]>("snapshots") : [],
      props.tab==="issues"?props.api<{ id: string; error: string }[]>("quality-issues"):[],
    ]);
    list.value = arr;
    issues.value = alerts;
  } catch (e) {
    error.value = String(e);
  } finally {loaded.value=true}
}
onMounted(load);
onKpi(['data','model_readiness'],()=>{if(!busy.value&&loaded.value&&!asof)return load()})
const base=computed(()=>list.value.find(s=>s.snapshot===props.selected));
const from=ref(""),to=ref(""),symbols=ref<string[]>([]);
watch(()=>base.value?.snapshot,()=>{
  const s=base.value;
  if(s){from.value=s.start;to.value=s.end;symbols.value=s.symbols.filter(x=>x!==marketInfo.benchmark)}
});
async function freezeDataset(){
  if(!base.value||busy.value)return;
  busy.value=true; error.value=""; note.value="";
  try {
    const item=await props.api<Snapshot>("training-datasets",{method:"POST",body:JSON.stringify({
      snapshot_id:base.value.snapshot,start:from.value,end:to.value,symbols:symbols.value
    })});
    await load();
    emit("select",item.snapshot,item.created);
    note.value="已固定训练子集 "+timeNo(item.snapshot,item.created)+" · "+item.rows.toLocaleString()+" 条";
  } catch(e){error.value=String(e)}
  finally{busy.value=false}
}
async function upload() {
  if (!file.value || !consent.value || busy.value) return;
  busy.value = true;
  error.value = "";
  note.value = "";
  try {
    const item = await props.api<Snapshot>(
      "imports?declared=true&source=" + encodeURIComponent(source.value),
      {
        method: "POST",
        headers: { "Content-Type": "text/csv" },
        body: file.value,
      },
    );
    note.value =
      "已校验 " + item.rows.toLocaleString() + " 条记录，快照 " + timeNo(item.snapshot,item.created);
    await load();
    const current = list.value.find(s => s.snapshot === item.snapshot)
    if (current?.training_restriction) note.value += "。仅可浏览，" + current.training_restriction;
    else if (current && trainable(current)) emit("select", item.snapshot, item.created);
    else if (!current) note.value += "。请刷新列表确认快照状态。";
    else note.value += "。已入库，样本规模未满足训练条件。";
  } catch (e) {
    await load();
    error.value = String(e);
  } finally {
    busy.value = false;
  }
}
function trainable(item: Snapshot) {
  return (
    !item.training_restriction &&
    item.rows / item.symbols.length >= 1437 &&
    item.symbols.length >= 4 &&
    item.symbols.length <= 32 &&
    item.symbols.includes(marketInfo.benchmark)
  );
}
</script>
<template>
 <div class="db-view">
  <DataBrowser :editable="editable" v-if="page==='browser'||tab==='asof'||tab==='parts'||tab==='events'||page==='market'&&tab==='index'" :tab="tab" :api="api" :list="list" :scope="scope" :asof="tab==='asof'" :ingest="tab==='parts'"/>
  <MarketInventory :editable="editable" v-if="page==='market'&&['all','us','pool','etf','shared'].includes(tab)||tab==='gaps'" :api="api" :tab="tab"/>
  <DataStatus v-if="['live','providers','quota','tasks','backfill','issues','repair'].includes(tab)" :tab="tab" :page="page" :api="api" :editable="editable"/>
  <MarketData v-if="tab==='cn'||tab==='checks'" :cn="tab==='cn'" :api="api" :editable="editable"/>
  <section class="card" v-if="tab==='score'||tab==='uses'"><CenterGovernance :api="api" :editable="editable"/></section>
  <SnapshotTools v-if="loaded&&page==='snapshots'&&['detail','compare','lineage'].includes(tab)" :tab="tab" :api="api" :selected="browseId||selected" :list="list"/>
  <Quotes v-if="loaded&&(page==='prices'&&!['live','events'].includes(tab)||page==='market'&&tab==='all'&&list.length>0&&!asof)" :api="api" :scope="scope" :page="page" :tab="tab" :archive-available="archive?.available" :list="list" :sid="browseId||selected"/>
  <EquityArchive v-if="marketInfo.code==='US'&&page==='market'&&['all','us','delisted'].includes(tab)&&!asof" :api="api" :delisted="tab==='delisted'"/>
  <ReviewSeries v-if="(marketInfo.code==='CN'&&tab==='cn'||marketInfo.code==='US'&&tab==='history')&&!asof" :api="api"/>
  <template v-if="page==='market'&&tab==='pool'&&!asof">
    <section v-if="archive?.available" class="card">
      <div class="top">
        <h2>历史行情归档</h2>
        <span class="badge">截至 {{ archive.members.end }}</span>
      </div>
      <p>
        指数覆盖 {{ archive.index.start }} 至
        {{ archive.index.end }}。归档实验使用预选子集，完整覆盖情况如下。
      </p>
      <div class="facts">
        <span
          >指数交易日<b>{{ archive.index.rows.toLocaleString() }}</b></span
        >
        <span
          >历年成分代码<b>{{
            archive.members.tickers.toLocaleString()
          }}</b></span
        >
        <span
          >有效价格<b>{{ archive.members.observed.toLocaleString() }}</b></span
        >
        <span
          >缺失价格<b>{{ archive.members.missing.toLocaleString() }}</b></span
        >
      </div>
    </section>
    <p v-else class="notice">本地未配置历史归档，可导入已授权的日线文件。</p>
    <DynamicPools :api="api"
  /></template>
  <CollectionCenter v-if="['providers','diff','quota'].includes(tab)" :initial-tab="tab==='diff'?'质量核验':tab==='quota'?'调度与额度':'证券覆盖'" :api="api" :editable="editable" @ready="id => { emit('select', id); load() }"/>
  <section v-if="tab==='providers'" class="card">
    <h2>导入日线</h2>
    <p>
      使用 UTF-8 CSV，{{marketInfo.currency}}未复权价格，至少三只股票和
      {{marketInfo.benchmark}}。交易日期按{{marketInfo.time}}当地日期填写。文件上限 16 MB。
    </p>
    <p class="fields">date,symbol,open,high,low,close,volume,split,dividend</p>
    <small
      >无拆股时 split 填 1，无分红时 dividend 填 0。网页单机训练需至少 1,437
      个完整交易日，最多 31 只股票及 {{marketInfo.benchmark}}。</small
    >
    <form v-if="editable" class="row import" @submit.prevent="upload">
      <input
        type="file"
        accept=".csv,text/csv"
        aria-label="日线文件"
        required
        @change="(e) => (file = (e.target as HTMLInputElement).files?.[0])"
      />
      <input
        aria-label="来源名称"
        placeholder="来源名称"
        v-model.trim="source"
        minlength="2"
        maxlength="96"
        required
      />
      <label
        ><input
          type="checkbox"
          v-model="consent"
          required
        />已获本地研究授权</label
      >
      <button :disabled="busy || !consent || !file">
        {{ busy ? "核验中…" : "导入并校验" }}
      </button>
    </form>
    <p v-if="!editable">仅研究身份可导入已授权文件。</p>
    <p class="notice" v-if="note">{{ note }}</p>
    <a class="link" href="#/snapshots">可用快照</a>
    <a class="link" href="#/quality?tab=checks">登记或修订跨市场分区</a>
  </section>
  <p v-if="error" class="alert" role="alert">
    {{ error }} <button class="plain" @click="load">重试</button>
  </p>
  <section v-if="page==='snapshots'&&tab==='list'" class="card">
    <div class="top">
      <h2>数据快照</h2>
      <button class="plain" @click="load" :disabled="busy">刷新</button>
    </div>
    <p v-if="list.some(s=>s.training_restriction)" class="notice">标记为“仅浏览”的快照缺少训练、因子或验证用途授权。可在<a class="link" href="#/prices">行情与事件</a>查看日线。</p>
    <div v-if="selected" class="notice row">
      已选快照 <span :title="selected">{{timeNo(selected,base?.created)}}</span><button class="plain" @click="emit('select', '')">取消选择</button
      ><button :disabled="!base || !trainable(base)" @click="emit('create')">配置实验</button>
    </div>
    <details v-if="editable && base && trainable(base) && page==='snapshots'">
      <summary>截取训练区间与股票池</summary>
      <p>保留 {{marketInfo.benchmark}} 和原快照的逐日成分标记。至少选择 3 只股票和 1,437 个交易日。自选历史子集只用于研究。</p>
      <form @submit.prevent="freezeDataset">
        <div class="row">
          <label>起始日 <input type="date" v-model="from" :min="base.start" :max="to" required/></label>
          <label>截止日 <input type="date" v-model="to" :min="from" :max="base.end" required/></label>
          <button :disabled="busy||symbols.length<3">固定训练子集</button>
        </div>
        <div class="row">
          <label v-for="s in base.symbols.filter(x=>x!==marketInfo.benchmark)" :key="s"><input type="checkbox" :value="s" v-model="symbols"/>{{s}}</label>
        </div>
      </form>
      <p v-if="note" role="status">{{note}}</p>
    </details>
    <div v-if="list.length" class="scroll">
      <table>
        <thead>
          <tr>
            <th>快照编号</th>
            <th>来源</th>
            <th>日期</th>
            <th>标的数</th>
            <th>记录数</th>
            <th>质量</th>
            <th>训练</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="s in list"
            :key="s.snapshot"
            :class="{ chosen: selected === s.snapshot }"
          >
            <td tabindex="0" :title="s.snapshot"><a class="link" :href="dataLink('snapshots','detail',{sid:s.snapshot})">{{ timeNo(s.snapshot,s.created) }}</a>　<a class="link" :href="quoteLink(s.symbols[0],s.snapshot)">行情</a></td>
            <td>
              <span class="truncate" :title="s.source" tabindex="0">{{
                s.source
              }}</span>
            </td>
            <td>{{ s.start }} 至 {{ s.end }}</td>
            <td>
              <span tabindex="0" :title="s.symbols.join(' ')">{{
                s.symbols.length
              }}</span>
            </td>
            <td>{{ s.rows.toLocaleString() }}</td>
            <td>{{ s.quality }}</td>
            <td>
              <button
                class="link"
                :disabled="!trainable(s) || busy"
                @click="emit('select', s.snapshot, s.created)"
              >
                {{
                  s.training_restriction ? "仅浏览" : selected === s.snapshot
                    ? "已选择"
                    : trainable(s)
                      ? "选用"
                      : "规模不符"
                }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="!loaded" role="status">正在加载数据快照…</p>
    <p v-else-if="!error">当前{{marketInfo.label}}工作区尚无已发布的快照。共享日线需经过授权和核验才能作为研究输入。<a class="link" href="#/sources">查看数据源与采集</a></p>
  </section>
  <section class="card" v-if="tab==='issues'">
    <div class="top">
      <h2>历史隔离记录</h2>
      <button class="plain" @click="load">刷新</button>
    </div>
    <details v-if="issues.length">
      <summary>历史隔离记录 · {{ issues.length }} 条</summary>
      <p v-for="i in issues" :key="i.id">
        <small>{{ i.id }}</small> {{ issueText(i.error) }}
      </p>
    </details>
    <p v-else-if="!error">未发现历史隔离记录。</p>
  </section>
 </div>
</template>
