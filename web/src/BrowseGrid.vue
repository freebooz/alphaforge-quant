<script setup lang="ts">
import {ref,computed,watch,onBeforeUnmount} from 'vue'
const props=defineProps<{rows:Record<string,any>[];fields?:Record<string,string>;compact?:boolean;remote?:string;sortable?:string[];multi?:boolean;custom?:string}>()
const title:Record<string,string>={date:'日期',ticker:'证券代码',symbol:'证券代码',name:'名称',exchange:'市场',etf:'ETF',value:'数值',source:'来源',version:'版本',quality_status:'质量状态',data_version:'数据版本',source_id:'数据源',available_at:'可用时间',event_time:'事件时间',received_at:'接收时间',published_at:'发布时间',revised_at:'修订时间',at:'时间',open:'开盘',close:'收盘',high:'最高',low:'最低',volume:'成交量',start:'生效日',end:'退出日',start_day:'起始日',end_day:'结束日',missing:'缺失交易日',cik:'CIK',tag:'指标',ddate:'报告日期',uom:'单位',adsh:'披露编号',tenor:'期限',reason:'原因',halt_date:'停牌日',resume_date:'复牌日'}
const emit=defineEmits<{order:[value:string]}>()
const hidden=ref<string[]>([]),widths=ref<Record<string,number>>({}),copied=ref('')
const all=computed(()=>props.fields?Object.keys(props.fields):Object.keys(props.rows[0]||{}))
const keys=computed(()=>all.value.filter((k,i)=>!i||!hidden.value.includes(k)))
const pref=computed(()=>'afq.grid.'+props.custom+'.'+all.value.join('|'))
watch(pref,k=>{if(!props.custom)return;try{const p=JSON.parse(localStorage.getItem(k)||'{}');hidden.value=Array.isArray(p.hidden)?p.hidden:[];widths.value=p.widths||{}}catch{}},{immediate:true})
function remember(){if(props.custom)try{localStorage.setItem(pref.value,JSON.stringify({widths:widths.value,hidden:hidden.value}))}catch{}}
let stop=()=>{}
function resize(e:PointerEvent,k:string){
 const start=e.clientX,width=(e.target as HTMLElement).parentElement!.offsetWidth
 const move=(ev:PointerEvent)=>{widths.value[k]=Math.max(96,Math.min(1200,width+ev.clientX-start))}
 stop=()=>{window.removeEventListener('pointermove',move);window.removeEventListener('pointerup',stop);remember()}
 window.addEventListener('pointermove',move);window.addEventListener('pointerup',stop)
}
onBeforeUnmount(()=>stop())
const direction=(k:string)=>props.remote==null?(order.value===k?sign.value:0):props.remote.split(',').includes(k)?1:props.remote.split(',').includes('-'+k)?-1:0
async function copy(value:unknown){
 try{await navigator.clipboard.writeText(display(value));copied.value='已复制单元格'}catch{copied.value='无法使用剪贴板，请选中文字复制'}
}
const order=ref(''),sign=ref(1),page=ref(0),size=ref(50),query=ref('')
const sorted=computed(()=>{
 const key=order.value, term=query.value.trim().toLowerCase()
 const arr=term?props.rows.filter(r=>keys.value.some(k=>String(r[k]??'').toLowerCase().includes(term))):props.rows.slice()
 return !key?arr:arr.sort((a,b)=>sign.value*(typeof a[key]==='number'&&typeof b[key]==='number'?a[key]-b[key]:String(a[key]??'').localeCompare(String(b[key]??''),'zh-CN',{numeric:true})))
})
const visible=computed(()=>props.compact?sorted.value:sorted.value.slice(page.value*size.value,(page.value+1)*size.value))
const pages=computed(()=>Math.ceil(sorted.value.length/size.value))
const box=ref<HTMLElement>()
watch([query,size,order,sign,()=>props.rows],()=>page.value=0)
watch(()=>props.rows,()=>{query.value='';order.value=''})
watch(page,()=>box.value?.scrollTo({top:0}))
function sort(k:string,multi=false){
 if(props.remote!=null){
  const old=direction(k),arr=multi&&props.multi?props.remote.split(',').filter(v=>v&&v!==k&&v!=='-'+k):[]
  if(old!==-1)arr.push((old===1?'-':'')+k)
  emit('order',arr.slice(-3).join(','));return
 }
 if(order.value===k)sign.value*=-1;else{order.value=k;sign.value=1}}
const display=(v:any)=>v==null||v===''?'—':typeof v==='object'?JSON.stringify(v):typeof v==='boolean'?(v?'是':'否'):v==='audit_only'?'仅核验':String(v)
</script>
<template>
<div class="db-view">
 <details v-if="custom&&all.length"><summary>显示列与列宽 · 拖动表头右侧调节，双击单元格复制</summary>
 <div class="row"><label v-for="k in all.slice(1)" :key="k"><input type="checkbox" :checked="!hidden.includes(k)" @change="hidden=hidden.includes(k)?hidden.filter(x=>x!==k):[...hidden,k];remember()">{{fields?.[k]||title[k]||k}}</label>
 <button class="plain" @click="widths={};hidden=[];remember()">恢复默认</button></div></details>
 <small v-if="copied" role="status">{{copied}}</small>
 <div class="row" v-if="rows.length&&!compact">
  <input type="search" v-model="query" aria-label="筛选已加载记录" placeholder="筛选已加载记录">
  <small>匹配 {{sorted.length.toLocaleString()}} 条</small>
  <template v-if="rows.length>50">
   <select aria-label="每页行数" v-model="size"><option v-for="s in [20,50,100,200,500]" :key="s" :value="s">{{s}} 条/页</option></select>
   <button class="plain" :disabled="!page" @click="page--">上页</button><small>{{pages?page+1:0}} / {{pages}}</small>
   <button class="plain" :disabled="page+1>=pages" @click="page++">下页</button>
  </template>
 </div>
 <div class="scroll" ref="box" tabindex="0" v-if="sorted.length"><table>
 <thead><tr><th v-for="k in keys" :key="k" :style="widths[k]?{minWidth:widths[k]+'px'}:{}" :aria-sort="!direction(k)?'none':direction(k)===1?'ascending':'descending'"><button v-if="!sortable||sortable.includes(k)" class="link" @click="sort(k,$event.shiftKey)">{{fields?.[k]||title[k]||k}} {{direction(k)===1?'↑':direction(k)===-1?'↓':''}}</button><span v-else>{{fields?.[k]||title[k]||k}}</span><span v-if="custom" class="db-grip" @pointerdown.prevent="resize($event,k)"></span></th></tr></thead>
 <tbody><tr v-for="(r,i) in visible" :key="i">
  <td v-for="k in keys" :class="{'af-number':typeof r[k]==='number'}"  :key="k" @dblclick="custom && copy(r[k])"><slot :name="k" :row="r"><span class="db-clip" :style="widths[k]?{maxWidth:Math.max(70,widths[k]-28)+'px'}:{}" :tabindex="display(r[k]).length>20?0:undefined" :title="display(r[k])">{{display(r[k])}}</span></slot></td>
 </tr></tbody></table></div>
 <p v-else class="muted">{{query?'没有匹配的记录':'当前范围暂无可核验记录'}}</p>
</div>
</template>
