<script setup lang="ts">
import {onBeforeUnmount,onMounted,ref,watch} from "vue"
import type {Api} from "./research"
import {codeFor,quoteLink} from './dataNav'
import Drawer from "./Drawer.vue"
import EquityHistory from "./EquityHistory.vue"
import { securityName, venue, type EquityList, type EquitySelection } from "./equities"

type Security={code:string;alias?:string;name?:string;exchange?:string;identity_status:string;first_day?:string;last_day?:string;priced_days?:number;history?:EquitySelection}
type Detail={membership:unknown[];events:unknown[];gaps:{start_day:string;end_day:string;missing:number}[]}
const props=defineProps<{api:Api}>()
const input=ref<HTMLInputElement>()
const open=ref(false), term=ref(""), index=ref(0), busy=ref(false), error=ref("")
const matches=ref<Security[]>([]), chosen=ref<Security>(), detail=ref<Detail>()
let detailsRequest:AbortController|undefined
function shortcut(e:KeyboardEvent){
 if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="k"&&!document.querySelector("dialog[open]")){
  e.preventDefault()
  open.value=true
  input.value?.focus()
 }
}
onMounted(()=>window.addEventListener("keydown",shortcut))
onBeforeUnmount(()=>{
 window.removeEventListener("keydown",shortcut)
 detailsRequest?.abort()
})
watch([term,open], async ([query,visible],_,cleanup)=>{
 if(!visible) return
 index.value=0
 matches.value=[]
 error.value=""
 busy.value=false
 if(!query)return
 const req=new AbortController()
 cleanup(()=>req.abort())
 busy.value=true
 try{
  const code=codeFor(query).toUpperCase(), q=encodeURIComponent(code)
  const [coverage,history]=await Promise.allSettled([
   props.api<{items:Security[]}>("center/coverage?q="+q+"&page=0",{signal:req.signal}),
   props.api<EquityList>("center/equities?q="+q+"&size=8",{signal:req.signal})
  ])
  if(req.signal.aborted)return
  const rows=coverage.status==="fulfilled"?coverage.value.items:[]
  if(history.status==="fulfilled"&&history.value.summary){
   const snapshot=history.value.summary.snapshot
   const archived=history.value.items.map(item=>({
    code:item.code,name:securityName(item),exchange:venue(item.exchange),identity_status:"历史日线 · "+item.last,history:{item,snapshot}
   }))
   matches.value=[...archived,...rows].sort((a,b)=>Number(b.code===code)-Number(a.code===code))
  }else matches.value=rows
  const rank=(v:Security)=>Number(v.code===code)*4+(v.history?2:v.first_day?1:0)
  matches.value.sort((a,b)=>rank(b)-rank(a))
  if(coverage.status==="rejected"||history.status==="rejected")error.value="部分来源暂不可用，请稍后重试"
 }catch{
  if(!req.signal.aborted) error.value="证券查询失败，请重试"
 }finally{
  if(!req.signal.aborted)busy.value=false
 }
})
function closeDetail(){
 detailsRequest?.abort()
 chosen.value=undefined
 open.value=false
}
async function choose(row:Security){
 open.value=false
 if(row.first_day&&!row.history){chosen.value=undefined;location.hash=quoteLink(row.code);return}
 chosen.value=row
 error.value=""
 detail.value=undefined
 detailsRequest?.abort()
 if(row.history)return
 const req=detailsRequest=new AbortController()
 try{
  const result=await props.api<Detail>("center/detail?symbol="+encodeURIComponent(row.code),{signal:req.signal})
  if(!req.signal.aborted)detail.value=result
 }catch{
  if(!req.signal.aborted)error.value="证券详情暂不可用"
 }
}
function step(by:number){
 open.value=true
 index.value=Math.max(0,Math.min(index.value+by,matches.value.length-1))
 document.getElementById("af-opt-"+index.value)?.scrollIntoView({block:"nearest"})
}
</script>
<template>
  <div class="af-search" @focusout="e=>{if(!(e.currentTarget as Node).contains(e.relatedTarget as Node))open=false}" @keydown.esc="open=false">
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <circle cx="10" cy="10" r="7"/><path d="M15 15l6 6"/>
    </svg>
    <input ref="input" v-model.trim="term" aria-label="全局证券搜索" placeholder="代码、名称或拼音" maxlength="64"
      role="combobox" :aria-controls="open?'af-matches':undefined" :aria-expanded="open"
      :aria-activedescendant="open&&matches[index]?'af-opt-'+index:undefined" autocomplete="off"
      @focus="open=true" @click="open=true" @input="open=true" @keydown.down.prevent="step(1)" @keydown.up.prevent="step(-1)"
      @keydown.enter.prevent="open&&matches[index]&&choose(matches[index])"/>
    <kbd>Ctrl K</kbd>
    <button v-if="open" class="close-search" type="button" aria-label="关闭搜索" title="关闭搜索" @mousedown.prevent @click="open=false">×</button>
    <div v-if="open" class="af-pop" id="af-matches" role="listbox">
      <small v-if="!term">输入证券代码或名称检索</small>
      <small v-else-if="busy">检索中…</small>
      <small v-else-if="!matches.length&&!error">未找到证券</small>
      <small v-if="error">{{error}}</small>
      <button v-for="(r,i) in matches" :key="i" :id="'af-opt-'+i" class="af-result" role="option"
        :aria-selected="index===i" @mousedown.prevent @click="choose(r)">
        <strong>{{r.code}}　{{r.alias||''}} {{r.name}}</strong><small>{{r.exchange}} {{r.identity_status}}</small>
      </button>
    </div>
  </div>
  <EquityHistory v-if="chosen?.history" :api="api" :selection="chosen.history" @close="closeDetail"/>
  <Drawer v-else-if="chosen" :title="chosen.code+' · 证券详情'" @close="closeDetail">
    <h3>{{chosen.name || chosen.code}}</h3>
    <p>{{chosen.exchange}}　{{chosen.identity_status}}</p>
    <p v-if="chosen.first_day">{{chosen.first_day.slice(0,10)}} 至 {{chosen.last_day?.slice(0,10)}} · {{chosen.priced_days}} 个交易日</p>
    <p v-if="error" role="alert">{{error}}</p>
    <template v-else-if="detail">
      <p>历史指数成分区间 {{detail.membership.length}} · 停复牌公告 {{detail.events.length}}</p>
      <h3 v-if="detail.gaps.length">交易日缺口</h3>
      <p v-for="gap in detail.gaps" :key="gap.start_day">{{gap.start_day.slice(0,10)}} 至 {{gap.end_day.slice(0,10)}} · {{gap.missing}} 日</p>
    </template>
    <p v-else>正在加载证券详情…</p>
  </Drawer>
</template>
