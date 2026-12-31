<script setup lang="ts">
import {ref, watch, computed} from 'vue'
import {params,saveQuery,dataLink} from './dataNav'
import type {Api} from './research'
import Drawer from './Drawer.vue'
import BrowseGrid from './BrowseGrid.vue'
const props=defineProps<{api:Api;tab:string;editable:boolean;controlPanel?:boolean}>()
type Row=Record<string,any>
const q=params(),at=q.get('at')||'',term=ref(q.get('q')||''),page=ref(Number(q.get('page'))||0),busy=ref(false)
const result=ref<Row>(),error=ref(''),refresh=ref(0)
const kind=props.tab==='pool'?'intervals':props.tab==='gaps'?'gaps':'coverage'
const directory=['all','etf','shared'].includes(props.tab),size=ref(Number(q.get('size'))||50),sort=ref(q.get('sort')||''),note=ref(''),pending=ref(false)
const shared=computed(()=>props.tab==='shared'||!!result.value?.shared)
const fields=computed<Record<string,string>>(()=>shared.value?
 {code:'证券代码',alias:'检索别名',exchange:'末日交易所',asset:'末日类型',first_day:'首日',last_day:'末日',priced_days:'收盘价记录数'} as Record<string,string>:directory?{code:'代码',alias:'中文检索名',identity_status:'身份范围',name:'当前名称',exchange:'市场',etf:'ETF',first_day:'首日',last_day:'末日',complete_days:'量价完整日',completeness:'完整率 %'}:
 kind==='coverage'?{ticker:'历史代码',alias:'中文检索名',first_day:'首日',last_day:'末日',records:'记录数',complete_days:'量价完整日',completeness:'完整率 %',actions:'公司行动',sources:'来源'}:
 kind==='gaps'?{ticker:'历史代码',start_day:'缺口起始日',end_day:'结束日',missing:'缺少交易日',...(props.controlPanel&&props.editable&&!at?{repair:'补采操作'}:{})}:{ticker:'历史代码',start:'入选日',end:'退出日'} as Record<string,string>)
const selected=ref<Row>(),detail=ref<Row>(),detailError=ref('')
watch(selected,async(row,_,cleanup)=>{
 if(!row||shared.value)return
 const req=new AbortController()
 cleanup(()=>req.abort());detail.value=undefined;detailError.value=''
 const args=new URLSearchParams({symbol:row.code||row.ticker})
 if(at)args.set('at',new Date(at).toISOString())
 try{
 const d=await props.api<Row>('center/detail?'+args,{signal:req.signal})
 if(!req.signal.aborted)detail.value=d
 }catch(e){if(!req.signal.aborted)detailError.value=String(e)}
})
const rows=computed(()=>result.value?.items.map((r:Row)=>{
 const row={...r}
 for(const k of ['start','end','start_day','end_day','first_day','last_day'])if(row[k])row[k]=row[k].slice(0,10)
 return row
})||[])
const link=(row:Row)=>dataLink('prices','history',{symbol:row.ticker||row.code,snapshot:shared.value?'shared':'archive',...(at?{at}:{}),...(kind==='gaps'?{from:row.start_day,to:row.end_day}:{})})
const applied=ref(term.value)
function run(){applied.value=term.value;page.value=0;refresh.value++}
function order(k:string){sort.value=k;run()}
async function repair(row:Row){
 if(!props.controlPanel||!props.editable||at||pending.value||!confirm('申请 '+row.ticker+' '+row.start_day+' 至 '+row.end_day+' 的独立补采？任务将占用来源额度，复核前保留原归档。'))return
 pending.value=true;note.value=''
 try{
  const r=await props.api<Row>('center/browser/repair',{method:'POST',body:JSON.stringify({version:result.value?.version,ticker:row.ticker,start:row.start_day,end:row.end_day})})
  note.value=r.queued?'已提交 '+r.queued+' 项补采，等待调度及身份复核':'对应补采任务已经存在'
 }catch(e){note.value=String(e)}finally{pending.value=false}
}
watch([refresh,page],async(_,__,cleanup)=>{
 const req=new AbortController()
 cleanup(()=>req.abort())
 const args=new URLSearchParams({page:String(page.value),q:applied.value,size:String(size.value),sort:sort.value})
 if(!props.controlPanel)saveQuery({q:applied.value,page:String(page.value),size:String(size.value),sort:sort.value})
 busy.value=true; error.value='';result.value=undefined
 try{
  if(at)args.set('at',new Date(at).toISOString())
  if(props.tab==='shared')args.set('shared','true')
  if(props.tab==='etf')args.set('etf','true')
  if(!directory)args.set('kind',kind)
  const r=await props.api<Row>((directory?'center/coverage?':'center/browser/archive?')+args,{signal:req.signal})
  if(!req.signal.aborted)result.value=r
 }catch(e){if(!req.signal.aborted)error.value=String(e)}
 finally{if(!req.signal.aborted)busy.value=false}
},{immediate:true})
</script>
<template>
 <section class="card db-view">
  <div class="db-head"><h2>{{tab==='shared'?'共享日线目录':tab==='etf'?'ETF 名录':tab==='all'?'证券全景列表':tab==='pool'?'历史指数成分区间':tab==='gaps'?'缺失交易日':'美股历史归档'}}</h2>
  <small v-if="at">可见时点 {{at}}</small><a v-if="tab==='gaps'" href="#/sources?tab=backfill" class="link">查看补采进度 ›</a>
  <a v-if="tab==='gaps'&&editable&&!controlPanel&&!at" class="link" :href="dataLink('runtime','collect',{operation:'gaps',q:applied})">控制面板 · 历史补采</a></div>
  <form class="row" @submit.prevent="run"><input type="search" v-model="term" maxlength="64" aria-label="证券检索" :placeholder="directory?'证券代码、简称或名称':'证券代码或常用中文名'"><button :disabled="busy">查询</button>
   <button class="plain" type="button" @click="term='';run()">全部</button>
   <select v-model="size" aria-label="证券每页行数" @change="run"><option v-for="n in [20,50,100,200,500]" :key="n" :value="n">{{n}} 条/页</option></select>
   <template v-if="result"><small>共 {{result.total.toLocaleString()}} 条</small>
    <button type="button" class="plain" :disabled="page<=0" @click="page--">上一页</button>
    <input v-if="result.total" type="number" aria-label="跳至证券页" style="width:6em" min="1" :max="Math.ceil(result.total/size)" :value="page+1" @change="page=Math.max(0,Math.min(Math.ceil(result!.total/size)-1,Number(($event.target as HTMLInputElement).value)-1))"> / {{Math.ceil(result.total/size)}}
    <button type="button" class="plain" :disabled="(page+1)*size>=result.total" @click="page++">下一页</button>
   </template>
  </form>
  <small v-if="shared">按代码或已收录的别名检索共享收盘价。记录数不代表量价完整日，别名不代表已核验的当前名称。</small>
  <small v-else>点击历史代码查看行情。当前名录与历史代码分别展示，未经核验不合并同名记录。</small>
  <p role="status" v-if="note">{{note}}</p>
  <p v-if="error" class="alert">{{error}}</p><p v-else-if="busy">正在查询…</p>
  <p v-else-if="shared&&!rows.length">{{applied||tab==='etf'?'当前筛选条件没有匹配的共享日线。':'当前市场尚未接入共享日线。'}}</p>
  <BrowseGrid v-else :rows="rows" :fields="fields" compact :remote="sort" :sortable="Object.keys(fields).filter(k=>!['alias','repair'].includes(k))" @order="order">
    <template #repair="{row}"><button class="link" :disabled="pending" @click="repair(row)">申请补采</button></template>
    <template #ticker="{row}"><a class="link" :href="link(row)">{{row.ticker}}</a> <button class="link" @click="selected=row">详情</button></template>
    <template #code="{row}"><a v-if="shared||row.ticker" class="link" :href="link(row)">{{row.code}} ›</a><span v-else>{{row.code}}</span> <button class="link" @click="selected=row">详情</button></template>
  </BrowseGrid>
  <Drawer v-if="selected" :title="(selected.code||selected.ticker)+' · 证券详情'" wide @close="selected=undefined">
   <div class="db-view">
    <h3>{{selected.name||selected.alias||selected.ticker||selected.code}}　{{selected.exchange||selected.identity_status}}</h3>
    <small v-if="selected.reference">来源记录 {{selected.reference}}</small>
    <p>检索名仅用于查找。同代码的历史成分、公告和证券身份分别列示，关联须以来源标识为准。</p>
    <div class="row" v-if="shared">
     <span>{{selected.code}} · {{selected.first_day}} 至 {{selected.last_day}} · {{selected.priced_days}} 条收盘价</span>
     <a v-for="(v,k) in {history:'历史行情',chart:'K 线分析',compare:'多证券对比'}" :key="k" class="link" :href="dataLink('prices',k,{snapshot:'shared',symbol:selected.code})">{{v}}</a>
    </div>
    <div class="row" v-else-if="selected.ticker">
     <a class="link" :href="link(selected)">历史行情</a>
     <a v-for="(v,k) in {chart:'K 线分析',compare:'多证券对比',actions:'分红与拆股'}" :key="k" class="link" :href="dataLink('prices',k,{snapshot:'archive',symbol:selected.ticker,at})">{{v}}</a>
     <a class="link" :href="dataLink('quality','gaps',{q:selected.ticker,at})">查询缺口</a>
    </div>
    <p v-if="detailError">{{detailError}}</p>
    <template v-if="detail">
     <small>检索别名　{{detail.aliases?.join(' · ')||'未登记'}}</small>
     <h3>来源身份与历史代码</h3><BrowseGrid :rows="detail.history" :fields="{namespace:'来源',security_id:'来源标识',symbol:'代码',venue:'市场',status:'状态',known:'可见时间'}"/>
     <h3>同代码历史成分区间</h3><BrowseGrid compact :rows="detail.membership"/>
     <h3>停复牌与公司公告</h3><BrowseGrid compact :rows="detail.events"/>
     <h3>最近 50 段交易日缺口</h3><BrowseGrid compact :rows="detail.gaps"/>
    </template>
   </div>
  </Drawer>
 </section>
</template>
