<script setup lang="ts">
import {ref,computed,watch} from 'vue'
import {params,saveQuery,dataLink,quoteLink} from './dataNav'
import type {Api,Snapshot} from './research'
import BrowseGrid from './BrowseGrid.vue'
const props=defineProps<{api:Api;list:Snapshot[];selected:string;tab:string}>()
const sid=ref(params().get('sid')||props.selected||props.list[0]?.snapshot||'')
const target=ref(props.list.find(s=>s.snapshot!==sid.value)?.snapshot||'')
const current=computed(()=>props.list.find(s=>s.snapshot===sid.value))
const other=computed(()=>props.list.find(s=>s.snapshot===target.value))
const delta=ref<Record<string,any>>(),symbol=ref(''),term=ref(''),page=ref(0),loading=ref(false)
const proof=ref<Record<string,any>>(),error=ref('')
const diff=(a:Snapshot,b:Snapshot)=>a.symbols.filter(s=>!b.symbols.includes(s)).join('、')||'无'
watch(sid,async(id,_,cleanup)=>{
 saveQuery({sid:id})
 if(target.value===id)target.value=props.list.find(s=>s.snapshot!==id)?.snapshot||''
 if(!current.value||props.tab!=='lineage')return
 const req=new AbortController()
 cleanup(()=>req.abort())
 error.value='';proof.value=undefined
 try{
  const info=await props.api<Record<string,any>>('center/browser/lineage?snapshot='+id,{signal:req.signal})
  if(!req.signal.aborted)proof.value=info
 }catch(e){if(!req.signal.aborted)error.value=String(e)}
},{immediate:true})
watch([sid,target],()=>page.value=0)
watch([sid,target,term,page],async(_,__,cleanup)=>{
 if(props.tab!=='compare'||!current.value||!other.value)return
 const req=new AbortController()
 cleanup(()=>req.abort())
 delta.value=undefined;error.value='';loading.value=true
 try{
   const args=new URLSearchParams({before:sid.value,after:target.value,page:String(page.value),symbol:term.value})
   const r=await props.api<Record<string,any>>('center/browser/changes?'+args,{signal:req.signal})
   if(!req.signal.aborted)delta.value=r
 }catch(e){if(!req.signal.aborted)error.value=String(e)}
 finally{if(!req.signal.aborted)loading.value=false}
},{immediate:true})
</script>
<template>
<section class="card db-view">
 <div class="row"><label>快照 <select v-model="sid"><option v-for="s in list" :key="s.snapshot" :value="s.snapshot">{{s.snapshot}} · {{s.end}}</option></select></label>
 <label v-if="tab==='compare'">对比版本 <select v-model="target"><option v-for="s in list.filter(x=>x.snapshot!==sid)" :key="s.snapshot" :value="s.snapshot">{{s.snapshot}} · {{s.end}}</option></select></label></div>
 <template v-if="current">
  <h2>{{current.source}}</h2><small>{{current.start}} 至 {{current.end}} · {{current.rows.toLocaleString()}} 条 · {{current.quality}} · {{current.training_restriction||'使用前需核验业务准入'}}</small>
  <template v-if="tab==='compare'">
   <template v-if="other">
    <BrowseGrid compact :rows="[current,other]" :fields="{snapshot:'版本',source:'来源',start:'起始日',end:'截止日',rows:'记录数',quality:'质量',created:'创建时间'}"/>
    <p>对比版本相对所选快照，记录数变化 {{other.rows-current.rows}} 条，新增证券 {{diff(other,current)}}，移除证券 {{diff(current,other)}}。</p>
    <h3>逐字段变更 · 所选快照 → 对比版本</h3>
    <form class="row" @submit.prevent="page=0;term=symbol.trim()">
     <input type="search" placeholder="证券代码" v-model="symbol" maxlength="64"><button>筛选差异</button>
     <template v-if="delta"><small>{{delta.total.toLocaleString()}} 处变更</small>
     <button type="button" class="plain" :disabled="!page" @click="page--">上一页</button>{{page+1}} / {{Math.max(1,Math.ceil(delta.total/100))}}
     <button type="button" class="plain" :disabled="(page+1)*100>=delta.total" @click="page++">下一页</button></template>
    </form>
    <p v-if="error" class="alert">{{error}}</p><p v-if="loading">正在核对两份快照…</p>
    <BrowseGrid v-if="delta?.items.length" compact :rows="delta.items" :fields="{day:'交易日',symbol:'证券',change:'变更',field:'字段',previous:'原值',current_value:'对比值'}"/>
    <p v-else-if="delta">当前范围内无字段变更。</p>
   </template><p v-else>至少需要两个快照。</p>
  </template>
  <template v-else-if="tab==='lineage'">
   <p v-if="error" class="alert">{{error}}</p>
   <template v-if="proof"><p>父快照 {{proof.parent||'未登记'}}　上游分区 {{proof.parts.join('、')||'未登记'}}</p>
   <h3>同一上游分区的已登记依赖</h3><BrowseGrid :rows="proof.dependencies" :fields="{consumer:'用途',target:'下游对象',first_day:'首日',last_day:'末日',part_id:'分区'}"/></template>
  </template>
  <div class="row"><a class="link" v-for="s in current.symbols" :href="quoteLink(s,sid)" :key="s">{{s}} ›</a></div>
  <a class="link" :href="dataLink('snapshots','list')">返回快照列表</a>
 </template>
 <p v-else>当前列表中找不到所选快照，请核对版本。</p>
</section>
</template>
