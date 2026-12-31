<script setup lang="ts">
import { ref, onMounted, onUnmounted, watch as observe } from "vue";
import { changes } from "./workspaceActivity"
import type { Api,Snapshot } from "./research";
import CenterGovernance from "./CenterGovernance.vue"
import DataStatus from "./DataStatus.vue"
import MarketInventory from "./MarketInventory.vue"
import Grid from "./ProfitTable.vue"
import {issueText,quoteLink,codeFor,params} from './dataNav'
import Drawer from './Drawer.vue'
const props=defineProps<{api:Api;editable:boolean;controlPanel?:boolean;initialTab?:string}>()
const operations=[['audit','分区巡检'],['gaps','历史补采'],['tasks','任务复核'],['dataset','研究快照']]
const operation=ref(operations.find(([key])=>key===params().get('operation'))?.[0]||'')
const emit=defineEmits<{ready:[id:string]}>()
type Row=Record<string,any>
const state=ref<Row>(),check=ref<Row[]>([]),result=ref<Row>({items:[],total:0}),detail=ref<Row>(),name=ref(""),error=ref(""),busy=ref(false),watch=ref(""),maximum=ref(false),q=ref(""),page=ref(0),start=ref("2010-01-04"),note=ref("")
const tab=ref(props.initialTab||"证券覆盖"),tabs=["证券覆盖","数据版本","调度与额度","质量核验","业务准入与需求"]
const fmt=(n?:number)=>n==null?"—":Number(n).toLocaleString("zh-CN")
const day=(s?:string)=>s?.slice(0,10)??"—"
const time=(s:string)=>s?new Date(s).toLocaleString("zh-CN",{hour12:false}):"—"
const post=(body:Row)=>({method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})
const names=()=>watch.value.trim().toUpperCase().split(/[\s,，]+/).filter(Boolean)
let request:AbortController|undefined, listing:AbortController|undefined, inspection:AbortController|undefined
let active=true
const labels:Record<string,string>={running:"采集中",queued:"待采集",done:"已完成",ok:"等待增量",quota:"等待额度",locked:"权限受限",retry:"等待重试",quarantine:"隔离复核",resource:"等待资源",paused:"已暂停"}
async function search(n=0){
 listing?.abort()
 inspection?.abort()
 const current=listing=new AbortController()
 try{const data=await props.api<Row>("center/coverage?q="+encodeURIComponent(codeFor(q.value))+"&page="+n,{signal:current.signal})
 if(!current.signal.aborted){page.value=n;result.value=data;detail.value=undefined}}
 catch(e){if(!current.signal.aborted)error.value=String(e)}
}
async function inspect(s:string){
 inspection?.abort()
 const current=inspection=new AbortController()
 try{name.value=s;detail.value=undefined;const d=await props.api<Row>("center/detail?symbol="+encodeURIComponent(s),{signal:current.signal});if(!current.signal.aborted)detail.value=d}
 catch(e){if(!current.signal.aborted)error.value=String(e)}
}
async function load(initial=false){
 if(!active)return
 request?.abort()
 const current=request=new AbortController()
 const options={signal:current.signal}
 try{
 const s=await props.api<Row>("center",options)
 if(current.signal.aborted)return
 const first=initial||!state.value
 const refresh=state.value?.roots.archive?.id!==s.roots.archive?.id||state.value?.roots.directory?.id!==s.roots.directory?.id
 state.value=s
 if(first){watch.value=s.config.watch.join(", ");maximum.value=s.config.maximum;error.value=""}
 if(props.controlPanel)return
 if(first||refresh)await search(page.value)
 if(!current.signal.aborted&&tab.value==="质量核验"){
   const rows=await props.api<Row[]>("center/checks",options)
   if(!current.signal.aborted)check.value=rows
 }
 }catch(e){if(!current.signal.aborted)error.value=String(e)}
}
async function save(enabled:boolean){
 if(!props.controlPanel||!props.editable||busy.value)return
 busy.value=true;error.value="";note.value=""
 try{await props.api("center",post(enabled?{enabled,watch:names(),maximum:maximum.value}:{enabled}));await load(true)}
 catch(e){error.value=String(e)}finally{busy.value=false}
}
async function dataset(){
 if(!props.controlPanel||!props.editable||busy.value)return
 busy.value=true;error.value="";note.value=""
 try{
 const d=await props.api<Snapshot>("center/dataset",post({archive_id:state.value!.roots.archive.id,symbols:names(),start:start.value}))
 note.value="研究快照已选中 · "+d.snapshot+" · "+fmt(d.rows)+" 条"
 emit("ready",d.snapshot)
 }catch(e){error.value=String(e)}finally{busy.value=false}
}
observe(changes('data'),next=>{if(next&&!document.hidden&&!busy.value)void load()})
observe(tab,next=>{if(next==="质量核验")void load()})
onMounted(()=>void load(true))
onUnmounted(()=>{active=false;request?.abort();listing?.abort();inspection?.abort()})
</script>
<template>
<section class="card hub" data-testid="center">
<div class="row"><h2>数据采集中心</h2><strong>{{state?(state.config.enabled?'自动采集已启用':'已暂停'):'连接中'}}</strong><button type="button" @click="load(true)">刷新状态</button></div>
<p v-if="error" role="alert">{{error}}</p>
<template v-if="state">
<div class="hub-stats">
<div><small>当前名录 · 含 ETF</small><b>{{fmt(state.roots.directory?.rows)}}</b><small>{{day(state.roots.directory?.last)}} · Nasdaq</small></div>
<div><small>历史归档代码</small><b>{{fmt(state.roots.archive?.securities)}}</b><small>{{day(state.roots.archive?.first)}} 至 {{day(state.roots.archive?.last)}}</small></div>
<div><small>完整日线 / 应有交易日</small><b>{{fmt(state.roots.archive?.full)}}</b><small>共 {{fmt(state.roots.archive?.expected)}} 个证券交易日</small></div>
<div><small>缺失或未通过检查</small><b>{{fmt(state.roots.archive?.missing)}}</b><small>{{fmt(state.roots.archive?.gaps)}} 段待核验</small></div>
</div>
<a class="link" v-if="editable&&!controlPanel" href="#/runtime?tab=collect">控制面板 · 采集设置与启停</a>
<form v-if="editable&&controlPanel" class="row" @submit.prevent="save(true)">
<label>优先关注 <input v-model="watch" placeholder="GE, DHR, BWA" /></label>
<label><input type="checkbox" v-model="maximum"/> 最长可用历史</label>
<button :disabled="busy">{{state.config.enabled?'保存采集设置':'初始化并持续采集'}}</button>
<button v-if="state.config.enabled" type="button" :disabled="busy" @click="save(false)">暂停采集</button>
</form>
<small>默认回溯 50 年。关注列表用于行情优先级和研究快照，证券发现不设数量上限。{{state.push_enabled?'已配置 IEX 推送':'未启用实时推送'}}。</small>
<template v-if="controlPanel&&editable">
 <div class="row collection-actions" aria-label="数据采集操作">
  <button v-for="[key,label] in operations" :key="key" type="button" :aria-pressed="key===operation" @click="operation=key">{{label}}</button>
 </div>
 <CenterGovernance v-if="operation==='audit'" :api="api" :editable="editable" control-panel/>
 <MarketInventory v-else-if="operation==='gaps'" tab="gaps" :api="api" :editable="editable" control-panel/>
 <DataStatus v-else-if="operation==='tasks'" page="sources" tab="tasks" :api="api" :editable="editable" control-panel/>
 <template v-else-if="operation==='dataset'">
  <form v-if="editable&&state.roots.archive" class="row" @submit.prevent="dataset"><label>研究起点 <input v-model="start" type="date" required/></label><button :disabled="busy||names().length<3">校验关注列表并生成研究快照</button><small>3 至 31 只股票，基准以归档规则为准。仅历史研究，不计影子日。</small></form><p v-if="note">{{note}}</p>
  <small v-if="!state.roots.archive">等待归档版本就绪</small>
 </template>
</template>
<template v-if="!controlPanel">
<div class="row tabs"><button v-for="t in tabs" :key="t" type="button" :aria-pressed="tab===t" @click="tab=t">{{t}}</button></div>
<CenterGovernance v-if="tab===tabs[4]" :api="api" :editable="editable"/>
<template v-if="tab===tabs[0]">
<form class="row" @submit.prevent="search()"><input type="search" v-model="q" aria-label="检索证券" placeholder="证券代码或名称"/><button>检索</button><small>{{fmt(result.total)}} 条来源记录</small>
<button type="button" :disabled="page===0" @click="search(page-1)">上一页</button><button type="button" :disabled="(page+1)*30>=result.total" @click="search(page+1)">下一页</button></form>
<p>按同名代码并列检索，尚未确认跨期身份。完整率按首尾观测区间的交易日计算。空值表示缺少证据。</p>
<div class="scroll"><table><thead><tr><th>代码</th><th>身份核验</th><th>当前名称</th><th>市场</th><th>ETF</th><th>首日</th><th>末日</th><th>收盘有效</th><th>完整日线</th><th>应有日数</th><th>完整率</th></tr></thead>
<tbody><tr v-for="x in result.items"  :key="x.code+x.identity_status"><td><a v-if="x.first_day" class="link" :href="quoteLink(x.code)">行情</a> <button type="button" @click="inspect(x.code)">{{x.code}}</button></td><td>{{x.identity_status}}</td><td><span class="clip" tabindex="0" :title="x.name">{{x.name||'—'}}</span></td><td>{{x.exchange||'—'}}</td><td>{{x.etf||'—'}}</td><td>{{day(x.first_day)}}</td><td>{{day(x.last_day)}}</td><td>{{fmt(x.priced_days)}}</td><td>{{fmt(x.complete_days)}}</td><td>{{fmt(x.expected)}}</td><td>{{x.completeness==null?'—':x.completeness+'%'}}</td></tr></tbody></table></div>
<Drawer v-if="detail" :title="name+' · 证券详情'" @close="detail=undefined"><h3>{{name}} · 历史指数成分区间 {{detail.membership.length}} · 当期停复牌公告 {{detail.events.length}}</h3>
<Grid v-if="detail.identities?.length" :headers="['来源','证券标识','市场','状态','本机可见时间']" :rows="detail.identities.map((r:Row)=>[r.namespace,r.security_id,r.venue,r.status,time(r.known)])"/>
<p v-for="(ev,i) in detail.events" :key="i">{{ev.reason}} · {{ev.halt_date}} {{ev.halt_time}} → {{ev.resume_date}} {{ev.resume_trade}}</p>
<p v-if="!detail.gaps.length">未检出区间内缺口，或没有可核算的历史记录。</p>
<div v-else class="scroll"><table><thead><tr><th>缺口起始日</th><th>结束日</th><th>缺少交易日 · 最近 50 段</th></tr></thead><tbody><tr v-for="g in detail.gaps" :key="g.start_day"><td>{{day(g.start_day)}}</td><td>{{day(g.end_day)}}</td><td>{{fmt(g.missing)}}</td></tr></tbody></table></div></Drawer>
<a class="link" v-if="editable&&state.roots.archive" href="#/runtime?tab=collect&operation=dataset">控制面板 · 生成研究快照</a>
</template>
<div v-if="tab===tabs[1]" class="scroll"><table><thead><tr><th>分区</th><th>来源</th><th>版本</th><th>记录</th><th>隔离</th><th>最早</th><th>最新</th><th>本机可见时间</th><th>原始摘要</th></tr></thead><tbody><tr v-for="x in state.parts" :key="x.id"><td>{{x.stream}}</td><td>{{x.provider}}</td><td>{{x.revision}}</td><td>{{fmt(x.rows)}}</td><td>{{fmt(x.rejected??0)}}</td><td>{{day(x.first)}}</td><td>{{day(x.last)}}</td><td>{{time(x.committed)}}</td><td :title="x.sha">{{x.sha.slice(0,16)}}</td></tr></tbody></table></div>
<template v-if="tab===tabs[2]">
<div class="row"><strong v-for="t in state.tasks" :key="t.state">{{labels[t.state]||t.state}} {{fmt(t.n)}}</strong></div>
<p>本地请求预算按 UTC 日重置，接口授权仍以账户权限为准。</p>
<div class="scroll"><table><thead><tr><th>来源</th><th>接入配置</th><th>每分钟</th><th>今日已用</th><th>每日上限</th></tr></thead><tbody><tr v-for="s in state.sources" :key="s.provider"><td>{{s.provider}}</td><td>{{s.enabled?'已配置':'未启用'}}</td><td>{{s.minute}}</td><td>{{fmt(s.used)}}</td><td>{{fmt(s.day)}}</td></tr></tbody></table></div>
<p v-for="p in state.problems" :key="p.key_id">{{p.key_id}} · {{labels[p.state]}} {{issueText(p.message)}} · {{new Date(p.due*1000).toLocaleString()}}</p></template>
<template v-if="tab===tabs[3]"><p v-if="!check.length">等待可比数据分区。</p><div v-for="c in check" :key="c.pair"><h3>{{c.pair}}</h3><p>{{c.first}} 至 {{c.last}} · 重合 {{fmt(c.compared)}} 天 · 超过 {{c.tolerance}} {{c.unit}} 的差异 {{c.conflicts}} 天</p>
<div class="scroll" v-if="c.examples.length"><table><thead><tr><th>日期</th><th>左侧来源</th><th>右侧来源</th></tr></thead><tbody><tr v-for="e in c.examples" :key="e.day"><td>{{e.day}}</td><td>{{e.left}}</td><td>{{e.right}}</td></tr></tbody></table></div></div>
<h3>版本变动 · 待复核影响</h3><p v-if="!state.impacts.length">暂无版本变动。</p><p v-for="i in state.impacts" :key="i.id">{{time(i.stamp)}} · {{i.stream}} · {{i.consumers.review.length}} 个模型待排查</p></template>
</template></template>
</section>
</template>
<style scoped>
.hub{min-width:0;display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
.hub-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(185px,100%),1fr));gap:14px}
.hub-stats div{display:grid;gap:6px;padding:12px;background:var(--dq-bg-card-secondary);border-radius:10px}
.hub-stats b{font-size:1.45rem;font-variant-numeric:tabular-nums}
.hub button[aria-pressed=true]{box-shadow:inset 0 -3px #27ad9a}
.hub label{max-width:100%}.hub input{max-width:100%}
.hub .scroll{max-height:430px;overflow:auto}
.hub .clip{display:block;max-width:280px;overflow:hidden;text-overflow:ellipsis}
.hub .clip:focus{max-width:none}
.hub p{overflow-wrap:anywhere;margin:0}
</style>
