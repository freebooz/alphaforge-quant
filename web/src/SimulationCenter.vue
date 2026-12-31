<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { inject as injectScope } from 'vue'
const simulationStorageKey="simulation-account"+injectScope('storageScope',()=> '')()
import { useNumber, timeNo } from "./display"
const numberOf = useNumber()
import { computed,nextTick,onMounted,onBeforeUnmount,reactive,ref,watch } from "vue"
import Drawer from "./Drawer.vue"
import SimulationDashboard from "./SimulationDashboard.vue"
import { useFeed } from "./simulation-feed"
import {type Api,type Page,money,pct,tone} from "./research"
import SimulationInsights from "./SimulationInsights.vue"
import type {Trading} from './runtime'
const emit=defineEmits<{changed:[]}>()
const props=defineProps<{api:Api,page:Page,editable:boolean,canTrade:boolean,trade?:Trading,controlPanel?:boolean,refreshKey?:number,requestedAccount?:string}>()
type Item=Record<string,any>
type Account=Item & {orders:Record<string,Item>,positions:Record<string,Item>,quotes:Record<string,Item>,signals:Record<string,Item>}
type Data={book:Account,revision:number,metrics:Item,insights:Item,days:Item[],events:Item[],feedback:Item[],blocked:string,broker:Item[]}
type Directory={accounts:Item[],models:Item[],coverage:{enabled:boolean,selected:string[],uncovered:string[],limit:number},global_stop:Item,regular:boolean,now:number}
const info=ref<Directory>(),data=ref<Data>(),uid=ref(""),message=ref(""),error=ref(""),busy=ref(false)
const {live,channel,stale,connect,bus}=useFeed(props.api,uid)
const current=computed(()=>live.value?.account===uid.value && live.value.revision>=(data.value?.revision??0)?live.value:undefined)
const book=computed<Account|undefined>(()=>{
 const base=data.value?.book,k=current.value
 if(!base||!k)return base
 return {...base,seq:k.seq,model:k.model,version:k.version,strategy:k.strategy,positions:k.positions,orders:k.orders,status:k.status,runtime_state:k.runtime,
  quotes:k.quotes,signals:k.mode==='replay'?base.signals:k.signals,
  reason:k.reason,day:k.day,cash:k.cash,frozen:k.frozen,credit:k.credit,realized:k.realized,drawdown:k.max_dd,checked:k.checked}
})
const metrics=computed(()=>current.value?.metrics??data.value?.metrics)
const blocked=computed(()=>current.value?.blocked??data.value?.blocked??"")
const permission=computed(()=>stale.value?'OFF':current.value?.permission??'OFF')
function allowed(buy:boolean){return permission.value==='PAPER_ENABLED'||(!buy&&permission.value==='REDUCE_ONLY')}
const modes:Record<string,string>={manual:"手动模拟",auto:"自主模拟",assisted:"AI（人工智能）辅助",shadow:"隔离影子",replay:"历史回放"}
const states:Record<string,string>={NORMAL:"运行中",PAUSED:"暂停",EMERGENCY_STOP:"紧急停止",REDUCE_ONLY:"仅减仓",RESTRICTED:"限制新增",ARCHIVED:"已归档",RECONCILING:"待对账"}
const kinds:Record<string,string>={market:"市价",limit:"限价",stop:"止损",stop_limit:"止损限价",trailing:"移动止损",oco:"关联退出",bracket:"买入并保护",slice:"分批"}
const setup=reactive({name:"",mode:"manual",capital:100000,lag:1,model:"",stop:500,trail:800,take:1000,fee:100,slip:5,costing:"average",precision:"L3"})
const runtime:Record<string,string>={...states,PRE_MARKET:"盘前",POST_MARKET:"盘后",READY:"休市待命",STOPPED:"已停止",TRADING:"交易时段",WARMING_UP:"等待有效行情",DEGRADED:"持仓监控降级",ERROR:"时钟异常"}
const watchlist=ref(""),amount=ref(1000),creating=ref(false),detail=ref<Item>()
function inspectNode(node:Item){
 const fields={...detail.value}
 delete fields.节点记录
 detail.value={节点记录:node,...fields}
}
const order=reactive({symbol:"",buy:true,qty:1,kind:"market",tif:"DAY",limit:0,stop:0,take:0,trail:500,slice_qty:1})
const section=ref(props.page==="risk"?"风险与执行":props.page==="journal"?"流水":props.page==="signals"?"委托":"持仓")
const kind=ref(""),oid=ref(""),before=ref(0)
const usd=(n?:number)=>n==null?"—":marketInfo.prefix+money(n/100)
const time=(v?:number)=>v?new Date(v).toLocaleString("zh-CN",{timeZone:marketInfo.zone,hour12:false}):"—"
const chart=computed(()=>{
 const rows=data.value?.days??[]
 const low=Math.min(...rows.map(x=>x.nav)),high=Math.max(...rows.map(x=>x.nav))
 return rows.map((x,i)=>[i*900/Math.max(1,rows.length-1),high===low?56:104-96*(x.nav-low)/(high-low)].join(",")).join(" ")
})
import {changes} from './workspaceActivity'
let seq=0
const main=computed(()=>['account','trading-center'].includes(props.page)&&!props.controlPanel)
function selectAccount(id:string){
 if(id===uid.value)return
 clearTimeout(reloadTimer);reloadTimer=0;inspectId++
 data.value=undefined;uid.value=id;before.value=0;oid.value="";detail.value=undefined;order.symbol="";kind.value="";message.value=""
}
function switchAccount(id:string){
 if(props.requestedAccount&&id!==props.requestedAccount){
  location.hash=(props.controlPanel?'#/runtime?tab=accounts&account=':'#/'+props.page+'?account=')+encodeURIComponent(id)
  return
 }
 void load(id)
}
const accountLink=(page:string)=>'#/'+page+(uid.value?'?account='+encodeURIComponent(uid.value):'')
async function load(id=uid.value){
 if(id)selectAccount(id)
 const n=++seq
 try{
  const d=await props.api<Directory>("simulation")
  if(n!==seq)return
  info.value=d
  const prior=sessionStorage.getItem(simulationStorageKey)
  id=id||props.requestedAccount||d.accounts.find(x=>x.id===prior)?.id||d.accounts.find(x=>x.status!=="ARCHIVED")?.id||d.accounts[0]?.id
  if(id&&!d.accounts.some(x=>x.id===id)){
   selectAccount('')
   throw Error('指定模拟账户不可用，请核对账户编号或重新选择。')
  }
  selectAccount(id||'')
  if(!id){error.value="";return}
  const q=new URLSearchParams({kind:kind.value,order_id:oid.value})
  if(before.value)q.set("before",String(before.value))
  const item=await props.api<Data>("simulation/accounts/"+id+"?"+q)
  if(n!==seq)return
  if(item.book.id!==id)throw Error("账户编号与返回的账本不一致，已暂停展示。")
  sessionStorage.setItem(simulationStorageKey,id)
  data.value=item;error.value=""
 }catch(e){if(n===seq){data.value=undefined;error.value=String(e)}}
}
let retryKey="",retryBody=""
async function post(path:string,payload:Item){
 if(busy.value)return
 busy.value=true;message.value=""
 const body=JSON.stringify(payload)
 const url="simulation/accounts"+(path?"/"+uid.value+"/"+path:"")
 if(retryBody!==url+body){retryBody=url+body;retryKey=crypto.randomUUID()}
 try{
  const r=await props.api<Item>(url,{method:"POST",headers:{"Idempotency-Key":retryKey},body})
  emit("changed")
  retryBody="";creating.value=false
  before.value=0
  if(!path&&props.requestedAccount)switchAccount(r.id)
  else await load(path?uid.value:r.id)
  message.value=r.reason||"操作已记账"
  connect()
 }catch(e){message.value=String(e)}finally{busy.value=false}
}
function create(){
 const watch=watchlist.value.toUpperCase().split(/[,，\s]+/).filter(Boolean)
 return post("",{...setup,watch,model:setup.mode==="manual"?"":setup.model})
}
function place(){
 const k=order.kind
 return post("orders",{...order,symbol:order.symbol.trim().toUpperCase(),limit:["limit","stop_limit"].includes(k)?Math.round(order.limit*100):0,
 stop:["stop","stop_limit","bracket","oco"].includes(k)?Math.round(order.stop*100):0,take:["bracket","oco"].includes(k)?Math.round(order.take*100):0,
 trail:k==="trailing"?order.trail:0,slice_qty:k==="slice"?order.slice_qty:0})
}
function act(action:string,target=""){
 if(["withdraw","archive","start"].includes(action)&&!confirm("确认对模拟账户「"+book.value?.name+"」执行操作？"))return
 return post("action",{action,target,amount:["deposit","withdraw"].includes(action)?amount.value:0})
}
function protect(s:string,p:Item){
 const floor=prompt("止损价（"+marketInfo.currency+"），只能收紧",String(p.floor/100))
 if(!floor)return
 const take=prompt("止盈价（"+marketInfo.currency+"）",String(p.take/100))
 if(take)post("action",{action:"protect",target:s,floor:Math.round(Number(floor)*100),take:Math.round(Number(take)*100)})
}
const ledger=ref<HTMLElement>()
function viewSection(name:string){
 section.value=name
 void nextTick(()=>ledger.value?.scrollIntoView({block:'start'}))
}
let inspectId=0
async function inspect(value:Item){
 const account=uid.value,n=++inspectId
 if(!value.seq){detail.value=value;return}
 try{
  const record=await props.api<Item>('simulation/accounts/'+encodeURIComponent(account)+'/kpi/event/'+value.seq)
  if(account===uid.value&&n===inspectId)detail.value={事件时间:time(record.at),证券:record.symbol,原因:record.signal?.reason||record.reason||'—',...record}
 }catch{if(account===uid.value&&n===inspectId)message.value='暂时无法核验事件原始记录'}
}
const sorting=ref('weight'),direction=ref(-1),filter=ref('all')
const positions=computed(()=>{
 const b=book.value,k=current.value
 if(!b)return []
 const attribution=new Map(k?.attribution.rows.map(row=>[row.symbol,row]))
 return Object.entries(b.positions).map(([s,p])=>{
  const signal=b.signals[s],q=b.quotes[s],mv=p.mark*p.qty,pnl=mv-p.basis
  const distance=p.floor&&p.mark?1-p.floor/p.mark:null
  const change=signal?.valid?signal.delta:null
  const risk=q?.halted?'停牌':!q||q.stale?'行情过期':distance!=null&&distance<=.03?'接近止损':'正常'
  return {s,p,signal,q,mv,pnl,weight:k?.weights[s]??mv/metrics.value?.nav,distance,change,risk,contribution:attribution.get(s)}
 }).filter(x=>filter.value==='all'||(filter.value==='risk'?x.risk!=='正常':filter.value==='signal'?x.change!=null:filter.value==='positive'?x.pnl>0:x.pnl<0))
 .sort((a,b)=>{const sort=(row:typeof a)=>sorting.value==='distance'?row.distance??Infinity:sorting.value==='pnl'?row.pnl:sorting.value==='risk'?Number(row.risk!=='正常'):row.weight
 return direction.value*(sort(a)-sort(b))||a.s.localeCompare(b.s)})
})
function history(id="",cursor=0){
 section.value="流水";oid.value=id;before.value=cursor;load()
}
watch(()=>props.refreshKey,()=>{if(!busy.value){void load();connect()}})
watch([()=>current.value?.model,()=>current.value?.version,()=>current.value?.last_decision],()=>{
 const liveBook=current.value,base=data.value?.book
 if(!liveBook||!base||busy.value)return
 if(liveBook.model!==base.model||liveBook.version!==base.version||liveBook.last_decision!==base.last_decision)void load()
})
watch(section,v=>{if(uid.value&&v!=='持仓'&&(v!=='流水'||current.value?.seq!==data.value?.book.seq))void load()})
let reloadTimer=0
bus.on(['execution','curve','forecast','risk','market','holdings','health','statistics','snapshot','broker'],(item,topics)=>{
 const tab=section.value
 const detail=tab==='风险与执行'||tab==='分录与追溯'
 const linked=topics.has('snapshot')||topics.has('broker')||(detail&&topics.has('health'))||(tab==='账户对照'&&topics.has('statistics'))
 const changed=item.revision>(data.value?.revision??0)
 if(!busy.value&&!reloadTimer&&(linked||changed)&&(tab!=='持仓'||!main.value))
  reloadTimer=window.setTimeout(()=>{reloadTimer=0;if(!busy.value&&!document.hidden)void load()},900)
})
watch(changes('simulation'),next=>{
 if(next&&!busy.value&&!document.hidden&&(!uid.value||section.value==='账户对照'||props.controlPanel))void load()
})
onMounted(()=>load())
onBeforeUnmount(()=>{seq++;inspectId++;clearTimeout(reloadTimer)})
</script>
<template>
<div class="sim" :class="{'sim-workspace':!controlPanel}">
 <section class="card sim-head">
  <div class="top"><h1 v-if="!controlPanel&&page==='trading-center'">模拟交易中心</h1><h2 v-else>{{controlPanel?'账户监控':page==='risk'?'当前模拟账户风险':'模拟交易工作台'}}</h2><div class="row">
   <span class="flag ice">仅模拟 · {{marketInfo.currency}}</span>
   <select v-if="info?.accounts.length" aria-label="切换模拟账户" :disabled="busy" :value="uid" @change="switchAccount(($event.target as HTMLSelectElement).value)"><option v-if="!uid" disabled value="">请选择模拟账户</option><option v-for="a in info.accounts" :key="a.id" :value="a.id">{{a.name}} · {{modes[a.mode]}} · {{timeNo(a.id,a.created)}}</option></select>
   <button v-if="editable" @click="creating=!creating">{{creating?'收起':'新建模拟账户'}}</button>
  </div></div>
  <nav v-if="page==='trading-center'||page==='risk'" class="sim-nav" aria-label="模拟交易工作区"><a :href="accountLink('account')">模拟账户</a><a href="#/plan">模拟交易计划</a><a :href="accountLink('signals')">信号与委托</a><a :href="accountLink('journal')">成交与对账</a><a :href="accountLink('risk')">风险控制</a><a href="#/runtime?tab=trade">交易控制</a></nav>
  <p v-if="info&&!current">{{marketInfo.label+(info.regular?'正常交易时段':'非正常交易时段')}}　{{time(info.now)}} {{marketInfo.time}}　·　{{info.coverage.enabled?'计划订阅 '+info.coverage.selected.length+' / '+info.coverage.limit:'实时行情未启用或缺少授权'}}　<a href="#/sources" class="link">数据采集</a></p>
  <p v-if="(current?.stop??info?.global_stop)?.frozen" class="alert">全局紧急停止 · {{(current?.stop??info?.global_stop)?.reason}}</p>
  <p v-if="uid&&stale" role="status" class="alert">{{channel}} · 等待最新账户快照，已有数值仅供核对。</p>
  <p class="alert" v-if="error" role="alert">{{error}} <button v-if="!info" class="link" @click="load()">重新读取账户</button></p><p role="status" v-if="message">{{message}}</p>
  <form v-if="creating" @submit.prevent="create">
   <h3>独立实验 · 新账户初始暂停</h3>
   <div class="row">
    <label>账户名称<input v-model="setup.name" required maxlength="60"></label>
    <label>初始资金（{{marketInfo.currency}}）<input v-model.number="setup.capital" type="number" min="1000" required></label>
    <label>执行模式<select v-model="setup.mode"><option v-for="v in ['manual','assisted','auto','shadow']" :key="v" :value="v">{{modes[v]}}</option></select></label>
    <label v-if="setup.mode==='manual'">监控代码<input v-model="watchlist" placeholder="用逗号分隔" required></label>
    <label v-else>模型与融合策略<select v-model="setup.model" required><option value="">选择登记版本</option><option v-for="m in info?.models" :key="m.run_id" :value="m.run_id" :disabled="m.state==='quarantined'||(setup.mode!=='shadow'&&m.state!=='paper')">{{numberOf(m.run_id)}} · v{{m.version}} · {{m.state}}</option></select></label>
    <label>结算 T+<input v-model.number="setup.lag" type="number" min="1" max="20"></label>
    <label>持仓核算<select v-model="setup.costing"><option value="average">移动平均成本</option><option value="fifo">先进先出</option></select></label>
    <label>撮合精度<select v-model="setup.precision"><option value="L3">L3 报价与逐笔成交</option><option value="L2">L2 已完成分钟线估算</option></select></label>
   </div>
   <div class="row">
    <label>止损 bp（基点）<input type="number" v-model.number="setup.stop" min="50" max="500"></label>
    <label>移动保护 bp（基点）<input type="number" v-model.number="setup.trail"></label>
    <label>止盈 bp（基点）<input type="number" v-model.number="setup.take"></label>
    <label>每单佣金（美分）<input type="number" v-model.number="setup.fee"></label>
    <label>滑点 bp<input type="number" v-model.number="setup.slip"></label>
    <button :disabled="busy">创建并选择</button>
   </div>
  </form>
  <p v-else-if="info&&!info.accounts.length&&!error" role="status">当前{{marketInfo.label}}工作区尚无独立账户。{{editable?'可通过“新建模拟账户”建立独立账本。':'请联系有权限的用户建立模拟账户。'}}共享行情不会自动生成账户、持仓或订单。</p>
  <template v-if="book&&metrics&&data">
   <div v-if="page==='risk'" class="row">
    <strong>{{book.name}}</strong><span>{{book.id}}</span>
    <span>{{stale||!current?'授权待核验':permission==='PAPER_ENABLED'?'已授权模拟交易':permission==='REDUCE_ONLY'?'仅可减仓':'交易锁定'}}</span>
    <span>上次对账 {{time(book.checked)}} {{marketInfo.time}}</span>
    <a v-if="book.mode!=='replay'&&book.status!=='ARCHIVED'" class="link" :href="'#/runtime?tab=accounts&account='+uid">前往本账户监控与处置</a>
   </div>
   <p v-if="book.mode==='replay'" class="notice">历史回放 · 只读　截至 {{book.day}}　以下数据使用虚拟时钟，未计入正式前瞻。行情页列出末次估值和最近一次调仓判断。</p>
   <template v-if="!main">
   <div class="row" v-if="data.insights">
    <strong>{{book.mode==='replay'?'回放结束':runtime[book.runtime_state]||book.runtime_state}}</strong>
    <span>{{book.mode==='replay'?'L1 日线估算':book.precision==='L2'?'L2 分钟估算':'L3 逐笔'}} · {{book.costing==='fifo'?'先进先出':'平均成本'}}</span>
    <span>已接收 {{Object.keys(book.quotes).length}} 个代码</span>
    <span>活动委托 {{Object.keys(book.orders).length}} 笔</span>
    <span v-if="book.mode!=='replay'">接收延迟 P95 {{data.insights.latencies.length?data.insights.latencies[1]+' ms':'暂无样本'}}</span>
    <button class="link" v-if="data.insights.last_fill" @click="detail=data.insights.last_fill">最近成交 {{data.insights.last_fill.symbol}} · {{usd(data.insights.last_fill.price)}}</button>
   </div>
   <div class="row"><strong>{{book.mode==='replay'?'终态 · ':''}}{{states[book.status]}}</strong><span>{{book.reason||book.risk||'无已触发的风险限制'}}</span><span>结算 T+{{book.lag}} · {{book.strategy}} {{book.model?numberOf(book.model):""}} {{book.version?'v'+book.version:''}}</span><span v-if="blocked">{{blocked}}</span></div>
   <div class="facts">
    <span>时间加权收益率<b :class="tone(metrics.net_return)">{{pct(metrics.net_return,true)}}</b></span>
    <span>净资产<b>{{usd(metrics.nav)}}</b></span><span>可用资金<b>{{usd(metrics.available)}}</b></span><span>冻结资金<b>{{usd(book.frozen)}}</b></span><span>未结算<b>{{usd(metrics.unsettled)}}</b></span>
    <span>持仓市值<b>{{usd(metrics.market)}}</b></span><span>当日盈亏<b :class="tone(metrics.today)">{{usd(metrics.today)}}</b></span><span>累计净收益<b :class="tone(metrics.pnl)">{{usd(metrics.pnl)}}</b></span>
   </div>
   <div class="row"><span>初始 {{usd(book.initial)}}</span><span>现金 {{usd(book.cash)}}</span><span>已实现 {{usd(book.realized)}}</span><span>浮动 {{usd(metrics.unrealized)}}</span><span>应收 {{usd(book.credit)}}</span><span>仓位 {{pct(metrics.exposure)}}</span><span>回撤 {{pct(metrics.current_dd)}} / 最大 {{pct(book.drawdown)}}</span><span>成本 {{usd(metrics.cost)}}</span></div>
   </template>
   <p v-else-if="!current" role="status">{{channel}} · 正在核验账户快照，暂停交易操作。</p>
   <SimulationDashboard v-else :key="uid" :api="api" :live="current" :book="book" :refresh-key="refreshKey" :channel="channel" :stale="stale" :blocked="blocked" @inspect="inspect" @section="viewSection"/>
   <a class="link" v-if="!controlPanel&&canTrade&&book.mode!=='replay'&&book.status!=='ARCHIVED'" href="#/runtime?tab=accounts">控制面板 · 账户监控</a>
   <template v-if="controlPanel&&canTrade&&book.mode!=='replay'&&book.status!=='ARCHIVED'">
    <div class="row" v-if="book.mode!=='shadow'">
     <span>{{!trade?'授权待核验':trade.stop.frozen?'全局已冻结':permission==='PAPER_ENABLED'?'本账户已授权模拟交易':permission==='REDUCE_ONLY'?'本账户仅可减仓':'本账户交易已锁定'}}</span>
     <a class="link" href="#/runtime?tab=trade">交易控制</a>
    </div>
    <div class="row">
     <button @click="act('start')" :disabled="busy||book.status==='NORMAL'||!!blocked">启动账户监控</button>
     <button class="plain" @click="act('pause')">暂停</button><button class="plain" @click="act('reduce')">仅减仓</button>
     <button class="plain" @click="act('stop')">停止新增</button><button class="plain" @click="act('reconcile')">核对账本</button>
     <button class="danger" @click="act('emergency')">停止本账户</button>
    </div>
    <details><summary>资金存取与归档</summary><div class="row"><label>金额（{{marketInfo.currency}}）<input v-model.number="amount" type="number" min="1"></label>
    <button @click="act('deposit')">追加</button><button @click="act('withdraw')">提取</button><button class="plain" @click="act('archive')">归档账户</button></div></details>
   </template>
  </template>
 </section>
 <section v-if="!controlPanel&&book&&data&&metrics" ref="ledger" class="card sim-ledger">
  <div v-if="page!=='risk'" class="row"><button v-for="v in ['持仓','委托','行情与决策','流水','净值与复盘','风险与执行','分录与追溯','账户对照']" :key="v" :class="{plain:section!==v}" @click="section=v">{{v}}</button></div>
  <SimulationInsights v-if="data.insights&&(section==='风险与执行'||section==='分录与追溯')" :key="book.id" :api="api" :data="data" :trace="section==='分录与追溯'" @detail="detail=$event"/>
  <template v-if="section==='持仓'">
   <div class="sim-line">
    <select v-model="sorting" aria-label="持仓排序"><option value="weight">仓位比例</option><option value="pnl">浮动盈亏</option><option value="distance">距止损</option><option value="risk">持仓风险</option></select>
    <button class="plain" @click="direction*=-1">{{direction===1?'升序':'降序'}}</button>
    <select v-model="filter" aria-label="持仓筛选"><option value="all">全部持仓</option><option value="signal">有效预测</option><option value="risk">风险关注</option><option value="positive">浮盈</option><option value="negative">浮亏</option></select>
   </div>
   <div class="scroll"><table aria-label="实时持仓"><thead><tr>
    <th>证券</th><th>风险</th><th>持有</th><th>可卖</th><th>冻结</th><th>平均成本</th><th>最新估值</th><th>市值</th><th>仓位</th><th>浮盈亏</th><th>浮盈亏率</th><th>今日贡献</th><th>累计已实现</th><th>上涨概率</th><th>预期收益</th><th>建议</th><th>目标股数</th><th>止损</th><th>距止损</th><th>止盈</th><th>距止盈</th><th>最高</th><th>最低</th><th>建仓时间 · {{marketInfo.time}}</th><th>持仓小时</th><th>估值时间 · {{marketInfo.time}}</th><th>操作</th>
   </tr></thead><tbody><tr v-for="{s,p,signal,mv,pnl,weight,risk,distance,change,contribution} in positions" :key="s">
   <td>{{s}} {{book.quotes[s]?.name||''}}</td><td :class="risk==='正常'?'':'minus'">{{risk}}</td>
   <td>{{p.qty}}</td><td>{{p.qty-p.locked}}</td><td>{{p.locked}}</td><td class="af-number">{{usd(p.basis/p.qty)}}</td><td class="af-number">{{usd(p.mark)}}</td>
   <td class="af-number">{{usd(mv)}}</td><td class="af-number">{{pct(weight)}}</td><td :class="tone(pnl)">{{usd(pnl)}}</td><td :class="tone(pnl)">{{pct(p.basis?mv/p.basis-1:null,true)}}</td>
   <td :class="tone(contribution?.today)">{{usd(contribution?.today)}}</td><td class="af-number">{{usd(contribution?.realized)}}</td>
   <td class="af-number">{{pct(signal?.valid?signal.probability:null)}}</td><td class="af-number">{{pct(signal?.valid?signal.expected_return:null,true)}}</td>
   <td>{{change==null?'—':change>0?'加仓 '+change:change<0?'减仓 '+Math.abs(change):'持有'}}</td><td>{{signal?.valid?signal.target??'—':'—'}}</td>
   <td class="af-number">{{usd(p.floor||undefined)}}</td><td class="af-number">{{pct(distance)}}</td><td class="af-number">{{usd(p.take||undefined)}}</td><td class="af-number">{{pct(p.take&&p.mark?p.take/p.mark-1:null)}}</td>
   <td class="af-number">{{usd(p.high)}}</td><td class="af-number">{{usd(p.low)}}</td><td>{{time(p.opened)}}</td><td>{{current&&p.opened?((current.asof-p.opened)/3600000).toFixed(1):'—'}}</td><td>{{time(p.marked)}}</td>
   <td><button class="link" @click="history(p.entry)">入场记录</button> <button v-if="signal" class="link" @click="inspect(signal)">决策</button>
    <button v-if="canTrade&&book.mode!=='replay'" class="link" @click="protect(s,p)">收紧保护</button></td></tr></tbody></table></div>
   <p v-if="!Object.keys(book.positions).length">当前空仓，等待有效机会。</p>
  </template>
  <template v-if="section==='委托'">
   <form v-if="canTrade&&book.mode==='manual'&&book.status!=='ARCHIVED'" class="row" @submit.prevent="place">
    <label>证券<select v-model="order.symbol" required><option value="">选择代码</option><option v-for="s in book.watch" :key="s">{{s}}</option></select></label>
    <label>方向<select v-model="order.buy"><option :value="true">买入</option><option :value="false">卖出</option></select></label>
    <label>数量<input type="number" min="1" v-model.number="order.qty" required></label>
    <label>类型<select v-model="order.kind"><option v-for="(v,k) in kinds" :key="k" :value="k">{{v}}</option></select></label>
    <label>有效期<select v-model="order.tif"><option v-for="v in ['DAY','GTC','IOC','FOK']" :key="v">{{v}}</option></select></label>
    <label v-if="['limit','stop_limit'].includes(order.kind)">限价 $<input type="number" min=".01" step=".01" v-model.number="order.limit" required></label>
    <label v-if="['stop','stop_limit','oco','bracket'].includes(order.kind)">触发 $<input type="number" min=".01" step=".01" v-model.number="order.stop" required></label>
    <label v-if="['oco','bracket'].includes(order.kind)">止盈 $<input type="number" min=".01" step=".01" v-model.number="order.take" required></label>
    <label v-if="order.kind==='trailing'">回落 bp<input type="number" v-model.number="order.trail"></label>
    <label v-if="order.kind==='slice'">每批股数<input type="number" v-model.number="order.slice_qty"></label>
    <button :disabled="busy||!allowed(order.buy)">提交模拟委托</button>
   </form>
   <div class="scroll"><table><thead><tr><th>证券</th><th>方向</th><th>类型</th><th>有效期</th><th>委托</th><th>已成交</th><th>剩余</th><th>冻结</th><th>状态</th><th>提交时间</th><th>操作</th></tr></thead>
   <tbody><tr v-for="o in book.orders" :key="o.id"><td>{{o.symbol}}</td><td>{{o.buy?'买入':'卖出'}}</td><td>{{kinds[o.kind]}}</td><td>{{o.tif}}</td><td>{{o.qty}}</td><td>{{o.qty-o.left}}</td><td>{{o.left}}</td><td class="af-number">{{usd(o.reserve)}}</td><td>{{o.state}}</td><td>{{time(o.submitted)}}</td><td><button class="link" @click="history(o.id)">时间线</button> <button v-if="canTrade&&!o.protective&&book.mode!=='replay'" class="link" @click="act('cancel',o.id)">撤单</button></td></tr></tbody></table></div>
   <p v-if="!Object.keys(book.orders).length">无在途委托。已完成、过期及风控拒绝的记录可在流水中查阅。</p>
   <template v-if="data.broker?.length"><h3>Alpaca Paper（模拟券商）独立成交对照 · 不合并资产</h3>
   <div class="scroll"><table><thead><tr><th>客户端订单</th><th>外部状态</th><th>本地数量</th><th>本地均价</th><th>外部数量</th><th>外部均价（{{marketInfo.currency}}）</th></tr></thead>
   <tbody><tr v-for="r in data.broker" :key="r.client_id"><td>{{r.client_id}}</td><td>{{r.status}}</td><td>{{r.local_qty}}</td><td class="af-number">{{usd(r.local_avg)}}</td><td>{{r.receipt.filled_qty??'—'}}</td><td>{{r.receipt.filled_avg_price??'—'}}</td></tr></tbody></table></div></template>
  </template>
  <template v-if="section==='行情与决策'">
   <p>实时推送按部分市场口径显示，延迟综合逐笔量单列。模型沿用日线推理周期。监控缺口 {{info?.coverage.uncovered.join('、')||'无'}}</p>
   <div class="scroll"><table><thead><tr><th>代码</th><th>价格 / 中价</th><th>买价</th><th>卖价</th><th>来源</th><th>价格时间 · {{marketInfo.time}}</th><th>接收延迟</th><th>逐笔股数</th><th>延迟 SIP（综合行情）股数</th><th>SIP（综合行情）时间</th><th>上涨概率</th><th>预期收益</th><th>建议股数变化</th><th>原因</th><th>操作</th></tr></thead>
   <tbody><tr v-for="s in new Set([...book.watch,...Object.keys(book.quotes)])" :key="s"><td>{{s}}</td><td class="af-number">{{usd(book.quotes[s]?.price)}}</td><td class="af-number">{{usd(book.quotes[s]?.bid)}}</td><td class="af-number">{{usd(book.quotes[s]?.ask)}}</td><td>{{book.quotes[s]?.feed||'无行情'}} {{book.quotes[s]?.halted?'停牌':book.quotes[s]?.stale?'过期':''}}</td><td>{{time(book.quotes[s]?.at)}}</td><td>{{book.quotes[s]?.received?book.quotes[s].received-book.quotes[s].at+' 毫秒':'—'}}</td><td>{{book.quotes[s]?.volume||'—'}}</td><td>{{book.quotes[s]?.sip_size??'—'}}</td><td>{{time(book.quotes[s]?.sip_at)}}</td><td class="af-number">{{pct(book.signals[s]?.probability)}}</td><td class="af-number">{{pct(book.signals[s]?.expected_return)}}</td><td>{{book.signals[s]?.delta??'—'}}</td><td>{{book.signals[s]?.reason||'等待有效预测'}}</td><td><button class="link" v-if="book.signals[s]" @click="inspect(book.signals[s])">依据</button> <button v-if="canTrade&&book.mode==='assisted'&&book.signals[s]?.approved&&!book.signals[s].accepted" :disabled="busy||!book.signals[s].valid||!allowed(book.signals[s].delta>0)" @click="act('accept',s)">接受建议</button></td></tr></tbody></table></div>
  </template>
  <template v-if="section==='流水'">
   <div class="row"><select aria-label="筛选流水" v-model="kind" @change="history()"><option value="">所有事件</option><option v-for="v in ['DECISION','FILL','PARTIALLY_FILLED','CANCELLED','EXPIRED','RISK_REJECTED','WAIT','REVIEW','TRIGGER','FREEZE','RELEASE','SETTLED','DEPOSIT','WITHDRAWAL','OUTCOME']" :key="v">{{v}}</option></select><button v-if="oid||before" class="link" @click="history()">返回最新</button><span>共 {{book.seq}} 条事件 · 上次对账 {{time(book.checked)}}</span></div>
   <div class="scroll"><table><thead><tr><th>序号</th><th>业务时间 · {{marketInfo.time}}</th><th>事件</th><th>代码</th><th>成交股数</th><th>成交价</th><th>成本</th><th>已实现盈亏</th><th>现金变动</th><th>变动后</th><th>原因</th><th>记录</th></tr></thead>
   <tbody><tr v-for="r in data.events" :key="r.seq"><td>{{r.seq}}</td><td>{{time(r.at)}}</td><td>{{r.kind}}</td><td>{{r.symbol||'—'}}</td><td>{{r.kind==='FILL'?r.quantity:'—'}}</td><td class="af-number">{{usd(r.price)}}</td><td class="af-number">{{usd(r.cost)}}</td><td class="af-number">{{usd(r.realized)}}</td><td class="af-number">{{usd(r.before!=null?r.delta:undefined)}}</td><td class="af-number">{{usd(r.after)}}</td><td>{{r.reason||'—'}}</td><td><button class="link" @click="detail=r">详情</button> <button v-if="r.order_id" class="link" @click="kind='';history(r.order_id)">时间线</button></td></tr></tbody></table></div>
   <button class="plain" v-if="data.events.length===100" @click="history(oid,data.events[99].seq)">更早记录</button>
  </template>
  <template v-if="section==='净值与复盘'">
   <h3>日结净资产 · {{marketInfo.currency}}</h3>
   <template v-if="data.days.length>1"><svg viewBox="0 0 900 112" width="100%" role="img" aria-label="日结净资产走势"><polyline :points="chart" stroke="#239b89" fill="none" stroke-width="2.5"/></svg>
   <div class="top"><span>{{data.days[0].day}} · {{usd(data.days[0].nav)}}</span><span>{{data.days.at(-1)?.day}} · {{usd(data.days.at(-1)?.nav)}}</span></div></template>
   <p v-else>至少两个日结点后绘制净值曲线。</p>
   <p>已平仓 {{book.closed}} 次　佣金 {{usd(book.fees)}}　价差 {{usd(book.spread)}}　滑点 {{usd(book.slippage)}}　冲击 {{usd(book.impact)}}　<button class="link" @click="kind='REVIEW';history()">逐笔复盘</button></p>
   <div class="scroll"><table><thead><tr><th>交易日</th><th>净值</th><th>当日盈亏</th><th>已实现</th><th>浮动</th><th>回撤</th><th>累计成本</th></tr></thead><tbody><tr v-for="d in [...data.days].reverse()" :key="d.seq"><td>{{d.day}}</td><td class="af-number">{{usd(d.nav)}}</td><td class="af-number">{{usd(d.today)}}</td><td class="af-number">{{usd(d.realized)}}</td><td class="af-number">{{usd(d.unrealized)}}</td><td class="af-number">{{pct(d.current_dd)}}</td><td class="af-number">{{usd(d.cost)}}</td></tr></tbody></table></div>
   <p>研究反馈（只供复核）</p><div class="scroll"><table><thead><tr><th>事件序号</th><th>反馈目标</th></tr></thead><tbody><tr v-for="f in data.feedback" :key="f.seq+f.destination"><td>{{f.seq}}</td><td>{{f.destination}}</td></tr></tbody></table></div>
  </template>
  <template v-if="section==='账户对照'">
   <p>各账户单独记账。请核对资金、时段与成本口径后比较。</p>
   <div class="scroll"><table><thead><tr><th>名称</th><th>环境</th><th>策略</th><th>模型</th><th>状态</th><th>初始资金</th><th>结算</th><th>净资产</th><th>盈亏</th><th>成本</th><th>回撤</th></tr></thead><tbody><tr v-for="a in info?.accounts" :key="a.id"><td><button class="link" @click="load(a.id)">{{a.name}}</button></td><td>{{modes[a.mode]}}</td><td>{{a.strategy}}</td><td :title="a.model">{{a.model?numberOf(a.model):'—'}}</td><td>{{states[a.status]}}</td><td class="af-number">{{usd(a.initial)}}</td><td>T+{{a.lag}}</td><td class="af-number">{{usd(a.nav)}}</td><td class="af-number">{{usd(a.pnl)}}</td><td class="af-number">{{usd(a.cost)}}</td><td class="af-number">{{pct(a.current_dd)}}</td></tr></tbody></table></div>
  </template>
 </section>
 <Drawer v-if="detail" title="模拟交易记录" @close="detail=undefined">
 <div v-if="detail.委托时间线" class="scroll"><table>
 <thead><tr><th>序号</th><th>{{marketInfo.time}}时间</th><th>事件</th><th>证券</th><th>数量</th><th>价格</th><th>结果或原因</th><th>订单</th><th>依据</th></tr></thead>
 <tbody><tr v-for="x in detail.委托时间线" :key="x.seq">
 <td>{{x.seq}}</td><td>{{time(x.at)}}</td><td>{{x.stage}}</td><td>{{x.symbol}}</td><td>{{x.quantity??x.order?.qty??x.signal?.delta??(x.kind==='DECISION'?x.delta:'—')}}</td><td class="af-number">{{usd(x.price??x.exit_price)}}</td><td>{{x.reason||x.signal?.reason||(x.kind==='OUTCOME'?pct(x.actual):'—')}}</td><td>{{x.order_id||'—'}}</td><td><button class="link" @click="inspectNode(x)">查看节点</button></td>
 </tr></tbody></table></div>
 <div class="scroll"><table><thead><tr><th>字段</th><th>存档值</th></tr></thead><tbody><tr v-for="(v,k) in detail" :key="k"><td>{{k}}</td><td>{{typeof v==='object'?JSON.stringify(v):v}}</td></tr></tbody></table></div>
 </Drawer>
</div>
</template>
<style scoped>
.sim{min-width:0;max-width:100%}
.sim .row{margin:.8rem 0;flex-wrap:wrap;align-items:end}
.sim label{display:grid;gap:.28rem;min-width:0}
.sim input{width:10rem;max-width:100%}
.sim select{max-width:min(100%,21rem)}
.sim .scroll{max-height:480px}
.sim .scroll .link{white-space:nowrap}
.sim .drawer .scroll{max-height:80vh}
.sim .danger{background:var(--danger);color:white}
</style>
