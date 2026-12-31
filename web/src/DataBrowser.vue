<script setup lang="ts">
import {useMarket,coverageKey} from "./marketContext"
const marketInfo=useMarket()
import {onKpi} from "./workspaceActivity"
import {inject,computed,ref,watch,onBeforeUnmount} from 'vue'
import type {Api,Snapshot} from './research'
import {dataLink,library,params,saveQuery} from './dataNav'
import BrowseGrid from './BrowseGrid.vue'
type Row=Record<string,any>
const locationHash=()=>location.hash
const props=defineProps<{api:Api;tab:string;scope:string;list:Snapshot[];editable:boolean;asof?:boolean;ingest?:boolean}>()
const {recent,stars,star,visit,warning,clear}=library(props.scope)
const q=params(), text=ref(q.get('q')||''),stream=ref(props.tab==='events'?'halts':q.get('stream')||''),at=ref(q.get('at')||''),page=ref(Math.max(0,Number(q.get('batch'))||0)),rev=ref(q.get('revision')||''),busy=ref(false),error=ref(''),retry=ref(0)
const parts=ref<Row[]>([]),result=ref<Row[]>([]),versions=ref<Row[]>([]),version=ref<Row>()
const query=ref(q.get('term')||''),start=ref(q.get('start')||''),end=ref(q.get('end')||'')
const size=ref(Number(q.get('size'))||100),sort=ref(q.get('sort')||''),total=ref(0),sortable=ref<string[]>([])
const pages=computed(()=>Math.max(1,Math.ceil(total.value/size.value)))
const filters=()=>({term:query.value,start:start.value,end:end.value,size:String(size.value),sort:sort.value})
const format=ref('csv'),exporting=ref(false),progress=ref(''),lockedAt=ref(''),frozen=ref<Row>({})
let transfer:AbortController|undefined
function run(){page.value=0;retry.value++}
function order(v:string){sort.value=v;run()}
function seek(n:number){page.value=Math.max(0,Math.min(pages.value-1,Math.floor(n)))}
async function download(all=false){
 if(!version.value||exporting.value)return
 const ctrl=transfer=new AbortController(),chunks:BlobPart[]=[]
 const fmt=format.value,source=version.value,body={...frozen.value,version:source.id,revision:source.revision,format:fmt,batch:all}
 exporting.value=true;progress.value='正在核对导出权限…'
 try{
  let n=0,bytes=0
  do{
    const res=await props.api<Row>('center/browser/export',{method:'POST',signal:ctrl.signal,body:JSON.stringify({...body,...(all?{page:n/500,size:500}:{})})})
    if(ctrl.signal.aborted)return
    const raw=Uint8Array.from(atob(res.data),c=>c.charCodeAt(0))
    if((bytes+=raw.byteLength)>128*1024*1024)throw Error('超过本机单次导出 128 MiB，请缩小筛选范围。')
    if(all&&fmt==='json'){
      const arr=new TextDecoder().decode(raw)
      chunks.push((n?',':'[')+arr.slice(1,-1))
    }else chunks.push(raw)
    n+=res.count;progress.value='已生成 '+n+' / '+(all?res.total:n)+' 条'
    if(!all||n>=res.total)break
  }while(!ctrl.signal.aborted)
  if(ctrl.signal.aborted)return
  if(all&&fmt==='json')chunks.push(']')
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob(chunks));a.download=source.stream.replace(/[^A-Za-z0-9_-]/g,'_')+'-v'+source.revision+'.'+fmt
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000)
 }catch(e){progress.value=ctrl.signal.aborted?'已取消导出':String(e)}
 finally{exporting.value=false}
}
onBeforeUnmount(()=>transfer?.abort())
const category=(m:Row)=>m.stream==='archive'||m.stream.startsWith('bars/')||m.stream.startsWith('push/')?'quotes':
 ['SPX','VIX'].includes(m.stream)?'index':m.stream==='halts'||m.stream.startsWith('actions/')?'actions':
 ['sec','fmp'].includes(m.provider)?'finance':['fred','alfred','treasury','fed','bls','bea'].includes(m.provider)?'macro':'other'
const label:Record<string,string>={archive:'历史日线归档',directory:'证券名录',halts:'停复牌公告',SPX:'标普 500 指数',VIX:'波动率指数',treasury:'美国国债收益率',GDP:'国内生产总值',UNRATE:'失业率',CPIAUCSL:'消费者价格指数',DGS10:'十年期国债收益率',INDPRO:'工业生产指数',M2SL:'货币供应量 M2',PAYEMS:'非农就业',DFF:'联邦基金利率'}
const title=(s:string)=>label[s]||(s.startsWith('treasury/')?'国债收益率 · '+s.slice(9):s.startsWith('sec/')?'上市公司财报 · '+s.slice(4):s)
const link=(s:string)=>dataLink(props.asof?'snapshots':'browser',props.asof?'asof':props.ingest?'all':props.tab==='events'?'actions':props.tab,{stream:s,at:at.value,q:text.value,...(stream.value?filters():{}),...(rev.value?{revision:String(rev.value)}:{}),...(page.value?{batch:String(page.value)}:{})})
const item=(s:string)=>({label:title(s)+(at.value?' · '+at.value:''),link:link(s)})
const tab=computed(()=>props.ingest||props.asof?'all':props.tab)
const saved=computed(()=>tab.value==='stars'?stars.value:recent.value)
const shared=inject(coverageKey,undefined)
const sharedRows=computed<Row[]>(()=>{
 const info=shared?.value
 if(!info?.bars||info.market!==marketInfo.code||at.value||props.asof||props.ingest||!['all','quotes'].includes(tab.value))return []
 return [{name:marketInfo.label+'共享日线',stream:'shared/'+info.market,provider:'市场共享库',rows:info.bars,first:info.first_day,last:info.last_day,shared:true}]
})
const cat=computed<Row[]>(()=>[...sharedRows.value,...parts.value.filter(m=>tab.value==='all'||category(m)===tab.value).map(m=>({...m,name:title(m.stream),committed:m.committed?.replace('T',' ').slice(0,19),first:m.first?.slice(0,10),last:m.last?.slice(0,10)}))])
const filtered=computed(()=>cat.value.filter(m=>[m.name,m.stream,m.provider].join(' ').toLowerCase().includes(text.value.trim().toLowerCase())))
const key=computed(()=>at.value?new Date(at.value).toISOString():'')
const edited=ref(false)
let req:AbortController|undefined
async function load(){
 req?.abort()
 const cur=req=new AbortController(),options={signal:cur.signal}
 busy.value=true;error.value='';result.value=[];version.value=undefined
 try{
  if(['stars','recent'].includes(tab.value))return
  const args=new URLSearchParams()
  if(key.value)args.set('at',key.value)
  if(!stream.value){
   if(!props.ingest)parts.value=[]
   const rows=await props.api<Row[]>('center/browser/catalog?'+args,options)
   if(!cur.signal.aborted)parts.value=rows
   return
  }
  args.set('stream',stream.value)
  if(!versions.value.length) {
   const v=await props.api<Row[]>('center/browser/versions?'+args,options)
   if(cur.signal.aborted)return
   versions.value=v
  }
  if(!versions.value.length&&!rev.value)return
  const revision=rev.value||versions.value[0]?.revision
  if(!revision)throw Error('无法识别数据版本，请刷新后重试。')
  if(!lockedAt.value)lockedAt.value=key.value||new Date().toISOString()
  const body={stream:stream.value,page:page.value,size:size.value,sort:sort.value,q:query.value,at:lockedAt.value,revision:Number(revision),...(start.value?{start:start.value}:{}),...(end.value?{end:end.value}:{})}
  Object.entries(body).forEach(([k,v])=>args.set(k,String(v)))
  const s=await props.api<Row>('center/records?'+args,options)
  if(cur.signal.aborted)return
  frozen.value=body;total.value=s.total;sortable.value=s.fields||[]
  result.value=s.items;version.value=s.manifest
  saveQuery({...filters(),revision:rev.value,batch:page.value?String(page.value):''})
  visit(item(stream.value))
 }catch(e){if(!cur.signal.aborted)error.value=String(e)}
 finally{if(!cur.signal.aborted)busy.value=false}
}
watch([page,rev,retry],load,{immediate:true})

watch([rev,page],()=>saveQuery({revision:String(rev.value),batch:page.value?String(page.value):''}))
watch(text,()=>saveQuery({q:text.value}))
function apply(){edited.value=false;lockedAt.value='';if(at.value!==(params().get('at')||''))rev.value='';versions.value=[];page.value=0;saveQuery({at:at.value});retry.value++}
onBeforeUnmount(()=>req?.abort())
onKpi(['data'],()=>{if(props.ingest&&!busy.value&&!at.value)return load()})
</script>
<template>
<section class="card db-view">
 <template v-if="['recent','stars'].includes(tab)">
  <div class="db-head"><h2>{{tab==='recent'?'最近浏览':'我的收藏'}} · {{saved.length}}</h2><button v-if="tab==='recent'&&saved.length" class="plain" @click="clear">清空记录</button></div>
  <small>仅保存在本机当前浏览器，按登录身份区分。</small>
  <div v-for="v in saved" :key="v.link" class="db-head"><a class="link" :href="v.link">{{v.label}}</a><button class="plain" @click="star(v)">{{stars.some(x=>x.link===v.link)?'取消收藏':'收藏'}}</button></div>
  <p v-if="!saved.length">暂无记录。<a class="link" href="#/browser">浏览数据集</a></p>
 </template>
 <template v-else>
  <div class="db-head"><h2>{{stream?title(stream):asof?'历史时点查询':ingest?'最新入库分区':'数据集目录'}} <small v-if="!stream">· {{filtered.length}} 个数据流</small></h2>
   <a v-if="stream" class="link" :href="dataLink(asof?'snapshots':'browser',asof?'asof':tab==='events'?'actions':tab,{q:text,at})">返回目录</a>
   <button class="plain" @click="apply" :disabled="busy">刷新</button>
  </div>
  <form class="row" @submit.prevent="apply">
   <input v-if="!stream" type="search" v-model="text" placeholder="检索数据集、代码或来源" aria-label="检索数据集">
   <label>可见时点 <input type="datetime-local" v-model="at" @input="edited=true" aria-label="本地可见时点"></label>
   <button :disabled="busy">按时点查询</button><button type="button" class="plain" @click="at='';apply()">最新</button>
   <button v-if="!edited&&(text||stream||at)" type="button" class="link" @click="star(stream?item(stream):{label:'目录 · '+(text||at),link:locationHash()})">收藏查询</button>
  </form>
  <small>按本机时间选择可见时点，入库时间为 UTC。共享日线只展示最新数据，不参与历史时点回放。每个数据流展示当时可见的最新版本，来源之间可能存在重叠。</small>
  <div v-if="!stream&&!asof&&!ingest&&!at" class="row">
   <a v-if="['all','quotes'].includes(tab)" href="#/market" class="link">{{marketInfo.label}}证券目录 ›</a>
   <a v-if="['all','quotes'].includes(tab)" href="#/snapshots" class="link">研究快照 · {{list.length}} 份 ›</a>
   <a v-if="marketInfo.code!=='US'&&['all','quotes'].includes(tab)" href="#/market?tab=cn" class="link">{{marketInfo.label}}日线分区 ›</a>
   <a v-if="marketInfo.code==='US'&&['all','index'].includes(tab)" href="#/market?tab=pool" class="link">历史指数成分 ›</a>
   <a v-if="['all','actions'].includes(tab)" href="#/prices?tab=actions" class="link">分红与拆股 ›</a>
  </div>
  <form v-if="stream" @submit.prevent="run" class="row">
   <input type="search" maxlength="128" v-model="query" aria-label="全量筛选" placeholder="搜索整个数据版本">
   <label>从 <input type="date" v-model="start" aria-label="记录起始日"></label>
   <label>至 <input type="date" v-model="end" aria-label="记录截止日"></label>
   <button :disabled="busy||edited">筛选全部记录</button>
   <button type="button" class="plain" @click="query=start=end=sort='';run()">重置</button>
  </form>
  <p v-if="edited" role="status">时点已修改，点击“按时点查询”加载对应版本。</p><p v-else-if="busy" role="status">正在校验分区…</p><p v-else-if="error" role="alert" class="alert">{{error}}</p>
  <p v-else-if="stream&&!version&&!versions.length" role="status">
   {{at?'所选时点没有可见版本，请调整查询时间。':'当前'+marketInfo.label+'工作区尚无可用的'+title(stream)+'版本。'}}
   <a v-if="!at" href="#/sources" class="link">查看数据源与采集</a>
  </p>
  <template v-else-if="stream">
   <div class="row"><select aria-label="数据版本" v-model="rev" @change="page=0"><option value="">当前可见版本</option><option v-for="v in versions" :key="v.id" :value="String(v.revision)">第 {{v.revision}} 版 · {{v.committed}}</option></select>
    <small>{{version?.provider}} · 版本 {{version?.revision}} · 仅供核验</small>
    <span>共 {{total.toLocaleString()}} 条</span>
    <select aria-label="记录每页行数" v-model="size" @change="run"><option v-for="n in [20,50,100,200,500]" :key="n" :value="n">{{n}} 条/页</option></select>
    <button class="plain" :disabled="!page" @click="seek(0)">首页</button>
    <button class="plain" :disabled="!page" @click="seek(page-1)">上一页</button>
    <input type="number" min="1" style="width:6em" aria-label="跳至记录页" :max="pages" :value="page+1" @change="seek(Number(($event.target as HTMLInputElement).value)-1)"> / {{pages}}
    <button class="plain" :disabled="page+1>=pages" @click="seek(page+1)">下一页</button>
    <button class="plain" :disabled="page+1>=pages" @click="seek(pages-1)">末页</button>
   </div>
   <small>点击列名对整个数据版本排序，按住 Shift 可追加排序列（最多三列）。{{sort?'当前排序 '+sort:''}}</small>
   <div v-if="editable&&result.length" class="row">
    <select aria-label="导出格式" v-model="format" :disabled="exporting"><option v-for="f in ['csv','json','xlsx','parquet']" :key="f" :value="f">{{f.toUpperCase()}}</option></select>
    <button class="plain" :disabled="exporting" @click="download()">导出当前页</button>
    <button v-if="['csv','json'].includes(format)" class="plain" :disabled="exporting" @click="download(true)">导出筛选结果</button>
    <button v-if="exporting" class="plain" @click="transfer?.abort()">取消导出</button>
    <small role="status">{{progress||'仅供授权本地留存，导出期间请保留此页面。'}}</small>
   </div>
   <BrowseGrid :rows="result" compact :custom="scope+'.'+stream" :remote="sort" :sortable="sortable" multi @order="order"/>
  </template>
  <BrowseGrid v-else compact :rows="filtered" :fields="{name:'数据集',stream:'代码',provider:'来源',revision:'版本',rows:'记录数',first:'最早日期',last:'最新日期',committed:'入库时间 UTC',fav:'收藏'}">
   <template #name="{row}"><a v-if="row.shared" class="link" href="#/market?tab=shared">{{row.name}}</a><a v-else class="link db-clip" :title="row.name" :href="row.stream==='archive'?dataLink('market','us',{at}):link(row.stream)">{{row.name}}</a></template>
   <template #fav="{row}"><a v-if="row.shared" class="link" href="#/prices?tab=history&amp;snapshot=shared">查看行情</a><button v-else class="link" @click="star(row.stream==='archive'?{label:row.name,link:dataLink('market','us',{at})}:item(row.stream))">{{stars.some(v=>v.link===(row.stream==='archive'?dataLink('market','us',{at}):link(row.stream)))?'★ 已收藏':'☆ 收藏'}}</button></template>
  </BrowseGrid>
 </template>
 <small v-if="warning">{{warning}}</small>
</section>
</template>
