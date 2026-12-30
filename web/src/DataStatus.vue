<script setup lang="ts">
import {onKpi} from "./workspaceActivity"
import {ref,onMounted,onBeforeUnmount,computed} from 'vue'
import type {Api} from './research'
import {issueText,sections,dataLink} from './dataNav'
import BrowseGrid from './BrowseGrid.vue'
type Row=Record<string,any>
const props=defineProps<{api:Api;tab:string;page:string;editable:boolean;controlPanel?:boolean}>()
const d=ref<Row>(),busy=ref(false),error=ref(''),ticks=ref<Row[]>([])
const req=new AbortController()

const state:Record<string,string>={ok:'成功',running:'执行中',locked:'受限',quota:'额度不足',retry:'重试中',quarantine:'隔离',resolved:'已解决',independent_blocked:'独立复核阻塞',failed:'失败',pending:'待执行',repairing:'补采中'}
const name=(s:string)=>state[s]||s
const providers=computed(()=>d.value?.providers?.map((row:Row)=>({
 ...row,last_ok:row.last_ok==null?null:new Date(row.last_ok).toLocaleString('zh-CN',{hour12:false})
}))||[])
const problems=computed(()=>d.value?.tasks.problems.map((v:Row)=>({...v,rawState:v.state,state:name(v.state),message:v.state==='quota'?(v.message?.includes('额度')?v.message:'额度恢复后自动重试'):issueText(v.message),due:v.due?new Date(v.due*1000).toLocaleString():null}))||[])
const action=ref(''),saving=ref(false)
async function retry(t:Row){
 if(!props.controlPanel||!props.editable||saving.value||!confirm('按现有调度、额度和授权重新核验 '+t.key_id+'？'))return
 saving.value=true;action.value=''
 try{
  await props.api('center/browser/retry',{method:'POST',body:JSON.stringify({key:t.key_id,checked:t.checked})})
  action.value=t.key_id+' 已排队，将按原计划时间重新核验。'
  await load()
 }catch(e){action.value=String(e)}finally{saving.value=false}
}
async function load(){
 if(busy.value)return
 busy.value=true;error.value=''
 try{
  const options={signal:req.signal}
  d.value=await props.api<Row>('center/kpis',options)
  if(props.tab==='live'){
    ticks.value=[]
    if(d.value.feed.enabled&&d.value.feed.received)ticks.value=(await props.api<Row>('center/records?stream=push%2Fiex',options)).items
  }
 }catch(e){if(!req.signal.aborted)error.value=String(e)}
 finally{busy.value=false}
}
onMounted(()=>load())
onBeforeUnmount(()=>{req.abort()})
onKpi(['data'],load)
</script>
<template>
<section class="card db-view">
 <div class="db-head"><h2>{{sections[page][tab]}}</h2><div class="row"><small v-if="d">{{new Date(d.as_of).toLocaleString()}}</small><button class="plain" @click="load" :disabled="busy">刷新</button></div></div>
 <p v-if="error" class="alert">{{error}} {{d?'上次结果已过期':''}}</p>
 <template v-if="d">
  <template v-if="tab==='live'"><strong>{{d.feed.feed}} · {{d.feed.status}}</strong>
   <p>目标 {{d.feed.target}}　订阅确认 {{d.feed.confirmed}}　接收 {{d.feed.received}}　时效达标 {{d.feed.fresh}}　随采集事件更新</p>
   <p v-if="!ticks.length">暂无实时记录。<a class="link" href="#/sources?tab=quota">检查授权和订阅</a></p>
   <BrowseGrid v-else :rows="ticks"/>
  </template>
  <template v-if="['providers','quota'].includes(tab)">
   <BrowseGrid :rows="providers" :fields="{provider:'数据源',authorized:'已授权',ready:'已就绪',current:'分钟已用',minute:'分钟限额',used:'已用',limit:'额度',remaining:'剩余',last_ok:'最近成功（本地）'}" compact/>
  </template>
  <template v-if="['tasks','backfill'].includes(tab)">
   <div class="row"><span v-for="(n,k) in d.tasks.states" :key="k">{{name(String(k))}} {{n}}</span></div>
   <div v-if="tab==='backfill'">日线补采 {{d.tasks.backfill.done}} / {{d.tasks.backfill.planned}}　<progress v-if="d.tasks.backfill.planned" :value="d.tasks.backfill.done" :max="d.tasks.backfill.planned"/>　今日修复尝试 {{d.tasks.today?.repairs??'—'}}　<a href="#/quality?tab=gaps" class="link">查看缺口</a></div>
  </template>
  <template v-if="['tasks','backfill','issues'].includes(tab)">
   <h3>需关注的采集任务</h3>
   <a v-if="editable&&!controlPanel" class="link" href="#/runtime?tab=collect&operation=tasks">控制面板 · 任务复核</a>
   <BrowseGrid :rows="problems" :fields="{key_id:'任务',state:'状态',attempts:'尝试次数',message:'影响与处理',checked:'最近检查',due:'下次调度',action:'核查操作'}">
    <template #action="{row}"><button v-if="editable&&controlPanel&&row.checked&&['retry','quarantine'].includes(row.rawState)" class="link" @click="retry(row)" :disabled="saving">申请复核</button><a v-else class="link" href="#/sources?tab=quota">核对授权</a></template>
   </BrowseGrid>
   <p v-if="action" role="status">{{action}}</p>
   <p v-for="t in problems.filter((x:Row)=>x.message?.includes('字段'))" :key="t.key_id">{{t.key_id}} · {{t.message}}</p>
  </template>
  <template v-if="['issues','repair'].includes(tab)">
   <p>今日新增 {{d.incidents.new}} 项　正在补采 {{d.incidents.repairing}} 项</p>
   <BrowseGrid :rows="d.incidents.items.map((r:Row)=>({...r,state:name(r.state),reason:issueText(r.reason)}))" :fields="{stream:'数据流',state:'状态',reason:'原因',opened:'发现时间',changed:'更新时间'}">
    <template #stream="{row}"><a class="link" :href="row.stream.startsWith('crosscheck/')?'#/quality?tab=diff':dataLink('browser','all',{q:row.stream})">{{row.stream}}</a></template>
   </BrowseGrid>
   <h3>近期处理记录</h3>
   <BrowseGrid :rows="d.incidents.notices.map((r:Row)=>({...r,kind:name(r.kind)}))" :fields="{stamp:'时间',kind:'事件',reference:'关联记录',target:'影响对象',consumer:'下游',conflicts:'冲突数'}"/>
  </template>
  <a v-if="editable&&!controlPanel&&page==='sources'" class="link" href="#/runtime?tab=collect">采集设置与启停 ›</a>
 </template>
</section>
</template>
