<script setup lang="ts">
import { loadPage } from "./pageLoader"
import {useMarket,type Coverage} from "./marketContext"
const context=useMarket()
import {computed,ref,shallowRef,onBeforeUnmount} from 'vue'
import {type Api,type Snapshot,type Page} from './research'
import {dataLink,quoteLink,params,saveQuery,library,codeFor} from './dataNav'
import BrowseGrid from './BrowseGrid.vue'
const PriceChart=loadPage(()=>import('./PriceChart.vue'))
type Row=Record<string,any>
const props=defineProps<{api:Api;archiveAvailable?:boolean;sid?:string;list:Snapshot[];page:Page;tab:string;scope:string}>()
const q=params(),at=q.get('at')||''
const sid=ref(q.get('snapshot')||(at?'archive':props.sid||props.list[0]?.snapshot||(props.archiveAvailable?'archive':'shared')))
const entry=computed(()=>props.list.find(s=>s.snapshot===sid.value))
const daily=computed(()=>/^daily-[a-f0-9]{64}$/.test(sid.value))
const symbol=ref(q.get('symbol')||entry.value?.symbols[0]||context.symbol),compare=ref(q.get('compare')||'')
const start=ref(q.get('from')||''),end=ref(q.get('to')||'')
const days=ref(Number(q.get('days')??(start.value||end.value||props.tab==='actions'?0:252)))
const series=shallowRef<Row[][]>([]),version=ref(''),error=ref(''),busy=ref(false),link=ref(''),label=ref('')
const {star,stars,visit,warning}=library(props.scope)
const isCompare=props.tab==='compare'
const localCode=(s:string)=>{
 const code=codeFor(s).toUpperCase()
 return context.code==='CN'&&(sid.value==='shared'||daily.value)?code.replace(/\.(SH|SZ|BJ)$/,''):code
}
function defaults(){
 if(daily.value&&isCompare&&!compare.value){
  compare.value=({CN:['600000','000001'],HK:['01299','02388'],US:['AAPL','MSFT']}[context.code as 'CN'|'HK'|'US']).find(s=>s!==symbol.value)||''
 }
 if(isCompare&&!compare.value&&sid.value!=='shared')compare.value=(entry.value?.symbols||[context.symbol,context.benchmark]).find(s=>s!==symbol.value)||''
}
defaults()
let request:AbortController|undefined
function update(){
 const values={snapshot:sid.value,symbol:symbol.value,from:start.value,to:end.value,days:String(days.value),compare:compare.value,...(at?{at}:{})}
 saveQuery(values)
 return dataLink('prices',props.tab,values)
}
function changeSource(){
 if(entry.value&&!entry.value.symbols.includes(symbol.value))symbol.value=entry.value.symbols[0]
 compare.value='';defaults()
 if(props.page==='market'){saveQuery({snapshot:sid.value});return}
 load(sid.value==='shared')
}
function changeDate(){days.value=0;series.value=[];link.value=''}
function calendar(years:number){
 const last=series.value[0]?.at(-1)?.date||entry.value?.end||new Date().toISOString().slice(0,10)
 const date=new Date(last+'T00:00:00Z')
 if(years===0)date.setUTCMonth(0,1)
 else date.setUTCFullYear(date.getUTCFullYear()-years)
 start.value=date.toISOString().slice(0,10);end.value=last;days.value=0;load()
}
function quick(){start.value='';end.value='';load()}
async function load(initial=false){
 request?.abort()
 const req=request=new AbortController()
 series.value=[];error.value='';version.value='';link.value='';busy.value=true
 try{
  symbol.value=localCode(symbol.value)
  if(sid.value==='shared'&&(initial||isCompare&&!compare.value)){
   const scope=await props.api<Coverage>('center/shared',{signal:req.signal})
   if(req.signal.aborted)return
   if(scope.market!==context.code)throw Error('当前市场已切换，请重新选择行情。')
   if(!scope.bars)throw Error(context.label+'尚未接入共享日线，请查看当前市场的采集状态。')
   if(initial&&!q.has('symbol'))symbol.value=scope.examples[0]
   if(isCompare&&!compare.value){
    compare.value=scope.examples.find(s=>s!==symbol.value)||''
    if(!compare.value)throw Error('没有第二只有共享行情的证券可供对比。')
   }
  }
  const codes=[...new Set([symbol.value,...(isCompare?compare.value.split(/[,，、\s]+/).map(localCode).filter(Boolean):[])])]
  if(!symbol.value||codes.length>5||isCompare&&codes.length<2)throw Error('请输入证券代码，对比时请选择 2 至 5 只不同证券。')
  if(start.value&&end.value&&start.value>end.value)throw Error('起始日不能晚于截止日。')
  if(!daily.value&&!['archive','shared'].includes(sid.value)&&!entry.value)throw Error('指定快照不在当前列表，请核对版本。')
  if(entry.value&&codes.some(c=>!entry.value!.symbols.includes(c)))throw Error('证券不在所选快照中，请核对代码或切换来源。')
  const href=update()
  const args=new URLSearchParams({snapshot:sid.value})
  if(start.value)args.set('start',start.value)
  if(end.value)args.set('end',end.value)
  if(at)args.set('at',new Date(at).toISOString())
  const results=await Promise.all(codes.map(symbol=>props.api<{items:Row[];version:string}>('center/browser/series?'+args+'&symbol='+encodeURIComponent(symbol),{signal:req.signal})))
  if(req.signal.aborted)return
  if(results.some(r=>r.version!==results[0].version))throw Error('查询期间归档版本已更新，请重新查询。')
  version.value=results[0].version
  const missing=codes.filter((_,i)=>!results[i].items.length)
  if(missing.length)throw Error(missing.join('、')+' 在所选来源与区间内没有记录。')
  const until=results[0].items.at(-1)!.date
  const cutoff=days.value>0?results[0].items.at(-days.value)?.date||results[0].items[0].date:''
  const groups=results.map(r=>r.items.filter(v=>v.date>=cutoff&&(!days.value||v.date<=until)).map(v=>({...v,date:v.date.slice(0,10)})))
  if(groups.some(a=>!a.length))throw Error('所选区间缺少对比行情，请扩大范围。')
  series.value=groups
  label.value=codes.join(' / ')+' · '+groups[0][0].date+' 至 '+groups[0].at(-1)!.date+' · '+(daily.value?'研究日线':sid.value==='archive'?'归档':sid.value==='shared'?'共享日线':sid.value)
  link.value=href
  visit({label:label.value,link:href})
 }catch(e){if(!req.signal.aborted)error.value=String(e).replace(/^Error: /,'')}
 finally{if(!req.signal.aborted)busy.value=false}
}
const rows=computed(()=>series.value.flat().filter(r=>props.tab!=='actions'||r.dividend>0||r.split>0&&r.split!==1).sort((a,b)=>b.date.localeCompare(a.date)))
const fullBars=computed(()=>series.value[0]?.some(r=>r.open!=null))
const fields=computed(():Record<string,string>=>daily.value||sid.value==='shared'&&context.code==='HK'&&fullBars.value?
 {date:'日期',symbol:'证券',open:'开盘',high:'最高',low:'最低',close:'收盘',volume:'成交量（股）',source:'来源'}:sid.value==='shared'?
 (fullBars.value?{date:'日期',symbol:'证券',open:'开盘',high:'最高',low:'最低',close:'收盘',volume:'成交量（股）',turnover:'成交额（元）',source:'来源'}:
 {date:'日期',symbol:'证券',close:'收盘价',source:'来源'}):props.tab==='actions'?{date:'日期',symbol:'证券',split:'拆股比例',dividend:'分红',close:'收盘价'}:
 {date:'日期',symbol:'证券',open:'开盘',high:'最高',low:'最低',close:'收盘',volume:'成交量',split:'拆股',dividend:'分红',...(sid.value==='archive'?{adj_close:'调整收盘价',source:'来源'}:{member:'当日成分',available_at:'可见时间'})})
if(props.page==='prices'){
 if(sid.value==='archive'&&!props.archiveAvailable&&!q.has('symbol'))error.value='当前没有可用历史归档，请先选择已核验快照或导入行情。'
 else load(true)
}
onBeforeUnmount(()=>request?.abort())
</script>
<template>
<section class="card db-view">
 <div class="db-head"><h2>{{page==='market'?context.label+'研究快照':tab==='actions'?'分红与拆股':isCompare?'多证券对比':'历史日线 · '+context.currency}}</h2>
  <select v-model="sid" aria-label="行情快照" @change="changeSource" :disabled="busy">
   <option v-if="page==='prices'&&!at" value="shared">市场共享日线</option>
   <option v-if="daily" :value="sid">日线研究归档 · {{sid.slice(6,18)}}</option>
   <option v-if="page==='prices'" value="archive">历史归档 · 按代码浏览</option>
   <option v-for="s in list.filter(s=>!at||s.created&&Date.parse(s.created)<=Date.parse(at))" :key="s.snapshot" :value="s.snapshot">{{s.end}} · {{s.snapshot}}</option>
  </select>
 </div>
 <small v-if="entry">{{entry.source}} · {{entry.start}} 至 {{entry.end}} · {{entry.quality}}　<a class="link" :href="dataLink('snapshots','detail',{sid})">快照明细</a></small>
 <small v-else-if="page==='prices'">历史代码仅供核验，与现行证券身份分开。{{at?'可见时点 '+at:''}}</small>
 <div class="row" v-if="page==='market'"><a class="link" v-for="s in entry?.symbols" :key="s" :href="quoteLink(s,sid)">{{s}} ›</a><span v-if="!entry">未选择可用快照</span></div>
 <template v-else>
  <form class="row" @submit.prevent="load()">
   <select v-if="entry" aria-label="行情代码" v-model="symbol" @change="load()" :disabled="busy"><option v-for="s in entry.symbols" :key="s">{{s}}</option></select>
   <input v-else aria-label="行情代码" v-model="symbol" @input="series=[]" placeholder="证券代码或中文简称" required maxlength="64" :disabled="busy">
   <input v-if="isCompare" aria-label="对比代码" v-model="compare" @input="series=[]" placeholder="对比代码，逗号分隔" :disabled="busy">
   <label>起始日 <input type="date" aria-label="行情起始日" v-model="start" @input="changeDate" :disabled="busy"></label>
   <label>截止日 <input type="date" aria-label="行情截止日" v-model="end" @input="changeDate" :disabled="busy"></label>
   <select v-model="days" aria-label="最近交易日" @change="quick" :disabled="busy"><option :value="0">{{start||end?'自定义区间':'全部日期'}}</option><option v-for="n in [5,20,60,64,126,252,756,1260,2520,5040,7560,12600]" :key="n" :value="n">最近 {{n}} 日</option></select>
   <button :disabled="busy">{{busy?'查询中…':'查询行情'}}</button>
   <button type="button" class="plain" :disabled="busy" @click="days=0;quick()">全部日期</button>
  </form>
  <div class="row"><small>以当前末日回溯</small><button v-for="n in [0,1,3,5,10,20,30,50]" :key="n" :disabled="busy" class="link" @click="calendar(n)">{{n?'近 '+n+' 年':'今年以来'}}</button></div>
  <p role="alert" class="alert" v-if="error">{{error}}</p>
  <p v-if="busy" role="status">正在读取行情…</p>
  <p v-else-if="(sid==='shared'||daily)&&tab==='actions'&&!error">当前行情没有可核验的分红和拆股字段，请选择包含公司行动的归档。</p>
  <template v-else-if="series.length">
   <p v-if="sid==='shared'&&!fullBars&&tab==='chart'">当前来源仅提供收盘价，已按实际收盘价绘制折线。</p>
   <div class="db-head"><strong>{{label}} · {{rows.length.toLocaleString()}} 条</strong><button class="plain" @click="star({label,link})">{{stars.some(v=>v.link===link)?'取消收藏':'收藏查询'}}</button></div>
   <small>版本 {{version}}　{{warning}}</small>
   <PriceChart :close-only="sid==='shared'&&!fullBars" v-if="isCompare||tab==='chart'" :series="series" :compare="isCompare"/>
   <BrowseGrid :rows="rows" :fields="fields" :custom="scope+'.quotes'"/>
  </template>
 </template>
</section>
</template>
