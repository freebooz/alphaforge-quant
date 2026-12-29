<script setup lang="ts">
import { computed,onMounted,onBeforeUnmount,reactive,ref } from "vue"
import {type Api,type Page,money,pct,tone} from "./research"
const props=defineProps<{api:Api,page:Page,editable:boolean}>()
type Item=Record<string,any>
type Account=Item & {orders:Record<string,Item>,positions:Record<string,Item>,quotes:Record<string,Item>,signals:Record<string,Item>}
type Data={book:Account,metrics:Item,days:Item[],events:Item[],feedback:Item[],blocked:string,broker:Item[]}
type Directory={accounts:Item[],models:Item[],coverage:{enabled:boolean,selected:string[],uncovered:string[],limit:number},global_stop:Item,regular:boolean,now:number}
const info=ref<Directory>(),data=ref<Data>(),uid=ref(""),message=ref(""),error=ref(""),busy=ref(false)
const book=computed(()=>data.value?.book),metrics=computed(()=>data.value?.metrics)
const modes:Record<string,string>={manual:"手动模拟",auto:"自主模拟",assisted:"AI 辅助",shadow:"隔离影子",replay:"历史回放"}
const states:Record<string,string>={NORMAL:"运行中",PAUSED:"暂停",EMERGENCY_STOP:"紧急停止",REDUCE_ONLY:"仅减仓",RESTRICTED:"限制新增",ARCHIVED:"已归档",RECONCILING:"待对账"}
const kinds:Record<string,string>={market:"市价",limit:"限价",stop:"止损",stop_limit:"止损限价",trailing:"移动止损",oco:"关联退出",bracket:"买入并保护",slice:"分批"}
const setup=reactive({name:"",mode:"manual",capital:100000,lag:1,model:"",stop:500,trail:800,take:1000,fee:100,slip:5})
const watchlist=ref(""),amount=ref(1000),creating=ref(false),detail=ref<Item>()
const order=reactive({symbol:"",buy:true,qty:1,kind:"market",tif:"DAY",limit:0,stop:0,take:0,trail:500,slice_qty:1})
const section=ref(props.page==="journal"?"流水":props.page==="signals"?"委托":"持仓")
const kind=ref(""),oid=ref(""),before=ref(0)
const usd=(n?:number)=>n==null?"—":"$"+money(n/100)
const time=(v?:number)=>v?new Date(v).toLocaleString("zh-CN",{timeZone:"America/New_York",hour12:false}):"—"
const chart=computed(()=>{
 const rows=data.value?.days??[]
 const low=Math.min(...rows.map(x=>x.nav)),high=Math.max(...rows.map(x=>x.nav))
 return rows.map((x,i)=>[i*900/Math.max(1,rows.length-1),high===low?56:104-96*(x.nav-low)/(high-low)].join(",")).join(" ")
})
let timer=0,seq=0
async function load(id=uid.value){
 const n=++seq
 try{
  const d=await props.api<Directory>("simulation")
  if(n!==seq)return
  info.value=d
  const prior=sessionStorage.getItem("simulation-account")
  id=id||d.accounts.find(x=>x.id===prior)?.id||d.accounts.find(x=>x.status!=="ARCHIVED")?.id||d.accounts[0]?.id
  if(id)sessionStorage.setItem("simulation-account",id)
  if(id!==uid.value){data.value=undefined;uid.value=id;before.value=0;oid.value="";detail.value=undefined;order.symbol=""}
  if(!id)return
  const q=new URLSearchParams({kind:kind.value,order_id:oid.value})
  if(before.value)q.set("before",String(before.value))
  const item=await props.api<Data>("simulation/accounts/"+id+"?"+q)
  if(n===seq){data.value=item;error.value=""}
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
  retryBody="";creating.value=false
  message.value=r.reason||"操作已记账";before.value=0
  await load(path?uid.value:r.id)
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
 const floor=prompt("止损价（美元），只能收紧",String(p.floor/100))
 if(!floor)return
 const take=prompt("止盈价（美元）",String(p.take/100))
 if(take)post("action",{action:"protect",target:s,floor:Math.round(Number(floor)*100),take:Math.round(Number(take)*100)})
}
function history(id="",cursor=0){
 section.value="流水";oid.value=id;before.value=cursor;load()
}
onMounted(()=>{load();timer=window.setInterval(()=>{if(!document.hidden&&!busy.value)load()},5000)})
onBeforeUnmount(()=>{seq++;clearInterval(timer)})
</script>
<template>
<div class="sim" @keydown.esc="detail=undefined">
 <section class="card">
  <div class="top"><h2>模拟交易工作台</h2><div class="row">
   <span class="flag ice">仅模拟 · USD</span>
   <select v-if="info?.accounts.length" aria-label="切换模拟账户" :disabled="busy" :value="uid" @change="load(($event.target as HTMLSelectElement).value)"><option v-for="a in info.accounts" :key="a.id" :value="a.id">{{a.name}} · {{modes[a.mode]}} · {{a.id.slice(0,8)}}</option></select>
   <button v-if="editable" @click="creating=!creating">{{creating?'收起':'新建模拟账户'}}</button>
  </div></div>
  <p v-if="info">{{info.regular?'美股正常交易时段':'美股非正常交易时段'}}　{{time(info.now)}} 美东　·　{{info.coverage.enabled?'IEX 部分市场 · 计划订阅 '+info.coverage.selected.length+' / '+info.coverage.limit:'实时推送未启用或缺少授权'}}　·　未覆盖 {{info.coverage.uncovered.length}} 只　<a href="#/sources" class="link">数据采集</a></p>
  <p v-if="info?.global_stop.frozen" class="alert">全局紧急停止 · {{info.global_stop.reason}}</p>
  <p class="alert" v-if="error" role="alert">{{error}}</p><p role="status" v-if="message">{{message}}</p>
  <form v-if="creating" @submit.prevent="create">
   <h3>独立实验 · 新账户初始暂停</h3>
   <div class="row">
    <label>账户名称<input v-model="setup.name" required maxlength="60"></label>
    <label>初始美元<input v-model.number="setup.capital" type="number" min="1000" required></label>
    <label>执行模式<select v-model="setup.mode"><option v-for="v in ['manual','assisted','auto','shadow']" :key="v" :value="v">{{modes[v]}}</option></select></label>
    <label v-if="setup.mode==='manual'">监控代码<input v-model="watchlist" placeholder="用逗号分隔" required></label>
    <label v-else>模型与融合策略<select v-model="setup.model" required><option value="">选择登记版本</option><option v-for="m in info?.models" :key="m.run_id" :value="m.run_id" :disabled="m.state==='quarantined'||(setup.mode!=='shadow'&&m.state!=='paper')">{{m.run_id.slice(0,12)}} · v{{m.version}} · {{m.state}}</option></select></label>
    <label>结算 T+<input v-model.number="setup.lag" type="number" min="1" max="20"></label>
   </div>
   <div class="row">
    <label>止损 bp<input type="number" v-model.number="setup.stop" min="50" max="500"></label>
    <label>移动保护 bp<input type="number" v-model.number="setup.trail"></label>
    <label>止盈 bp<input type="number" v-model.number="setup.take"></label>
    <label>每单佣金（美分）<input type="number" v-model.number="setup.fee"></label>
    <label>滑点 bp<input type="number" v-model.number="setup.slip"></label>
    <button :disabled="busy">创建并选择</button>
   </div>
  </form>
  <p v-else-if="info&&!info.accounts.length">尚无独立账户。新建账户后可查看资金、持仓和订单。已有日线实验在下方单独核算。</p>
  <template v-if="book&&metrics&&data">
   <p v-if="book.mode==='replay'" class="notice">历史回放 · 只读　截至 {{book.day}}　以下数据使用虚拟时钟，未计入正式前瞻。行情页列出末次估值和最近一次调仓判断。</p>
   <div class="row"><strong>{{book.mode==='replay'?'终态 · ':''}}{{states[book.status]}}</strong><span>{{book.reason||book.risk||'无已触发的风险限制'}}</span><span>结算 T+{{book.lag}} · {{book.strategy}} {{book.model}} {{book.version?'v'+book.version:''}}</span><span v-if="data.blocked">{{data.blocked}}</span></div>
   <div class="facts">
    <span>时间加权收益率<b :class="tone(metrics.net_return)">{{pct(metrics.net_return,true)}}</b></span>
    <span>净资产<b>{{usd(metrics.nav)}}</b></span><span>可用资金<b>{{usd(metrics.available)}}</b></span><span>冻结资金<b>{{usd(book.frozen)}}</b></span><span>未结算<b>{{usd(metrics.unsettled)}}</b></span>
    <span>持仓市值<b>{{usd(metrics.market)}}</b></span><span>当日盈亏<b :class="tone(metrics.today)">{{usd(metrics.today)}}</b></span><span>累计净收益<b :class="tone(metrics.pnl)">{{usd(metrics.pnl)}}</b></span>
   </div>
   <div class="row"><span>初始 {{usd(book.initial)}}</span><span>现金 {{usd(book.cash)}}</span><span>已实现 {{usd(book.realized)}}</span><span>浮动 {{usd(metrics.unrealized)}}</span><span>应收 {{usd(book.credit)}}</span><span>仓位 {{pct(metrics.exposure)}}</span><span>回撤 {{pct(metrics.current_dd)}} / 最大 {{pct(book.drawdown)}}</span><span>成本 {{usd(metrics.cost)}}</span></div>
   <template v-if="editable&&book.mode!=='replay'&&book.status!=='ARCHIVED'">
    <div class="row">
     <button @click="act('start')" :disabled="busy||book.status==='NORMAL'||!!data.blocked">启动或恢复</button>
     <button class="plain" @click="act('pause')">暂停</button><button class="plain" @click="act('reduce')">仅减仓</button>
     <button class="plain" @click="act('stop')">停止新增</button><button class="plain" @click="act('reconcile')">核对账本</button>
     <button class="danger" @click="act('emergency')">紧急停止</button>
    </div>
    <details><summary>资金存取与归档</summary><div class="row"><label>金额（美元）<input v-model.number="amount" type="number" min="1"></label>
    <button @click="act('deposit')">追加</button><button @click="act('withdraw')">提取</button><button class="plain" @click="act('archive')">归档账户</button></div></details>
   </template>
  </template>
 </section>
 <section v-if="book&&data&&metrics" class="card">
  <div class="row"><button v-for="v in ['持仓','委托','行情与决策','流水','净值与复盘','账户对照']" :key="v" :class="{plain:section!==v}" @click="section=v">{{v}}</button></div>
  <template v-if="section==='持仓'">
   <div class="scroll"><table><thead><tr><th>证券</th><th>持有</th><th>可卖</th><th>冻结</th><th>平均成本</th><th>最新估值</th><th>市值</th><th>浮盈亏</th><th>最高</th><th>最低</th><th>止损</th><th>止盈</th><th>估值时间 · 美东</th><th>操作</th></tr></thead>
   <tbody><tr v-for="(p,s) in book.positions" :key="s"><td>{{s}}</td><td>{{p.qty}}</td><td>{{p.qty-p.locked}}</td><td>{{p.locked}}</td><td>{{usd(p.basis/p.qty)}}</td><td>{{usd(p.mark)}} {{book.quotes[s]?.stale?'已过期':''}}</td><td>{{usd(p.qty*p.mark)}}</td><td>{{usd(p.qty*p.mark-p.basis)}}</td><td>{{usd(p.high)}}</td><td>{{usd(p.low)}}</td><td>{{usd(p.floor)}}</td><td>{{usd(p.take)}}</td><td>{{time(p.marked)}}</td><td><button class="link" @click="history(p.entry)">入场记录</button> <button v-if="editable&&book.mode!=='replay'" class="link" @click="protect(s,p)">收紧保护</button></td></tr></tbody></table></div>
   <p v-if="!Object.keys(book.positions).length">当前空仓，等待有效机会。</p>
  </template>
  <template v-if="section==='委托'">
   <form v-if="editable&&book.mode==='manual'&&book.status!=='ARCHIVED'" class="row" @submit.prevent="place">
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
    <button :disabled="busy">提交模拟委托</button>
   </form>
   <div class="scroll"><table><thead><tr><th>证券</th><th>方向</th><th>类型</th><th>有效期</th><th>委托</th><th>已成交</th><th>剩余</th><th>冻结</th><th>状态</th><th>提交时间</th><th>操作</th></tr></thead>
   <tbody><tr v-for="o in book.orders" :key="o.id"><td>{{o.symbol}}</td><td>{{o.buy?'买入':'卖出'}}</td><td>{{kinds[o.kind]}}</td><td>{{o.tif}}</td><td>{{o.qty}}</td><td>{{o.qty-o.left}}</td><td>{{o.left}}</td><td>{{usd(o.reserve)}}</td><td>{{o.state}}</td><td>{{time(o.submitted)}}</td><td><button class="link" @click="history(o.id)">时间线</button> <button v-if="editable&&!o.protective&&book.mode!=='replay'" class="link" @click="act('cancel',o.id)">撤单</button></td></tr></tbody></table></div>
   <p v-if="!Object.keys(book.orders).length">无在途委托。已完成、过期及风控拒绝的记录可在流水中查阅。</p>
   <template v-if="data.broker?.length"><h3>Alpaca Paper 独立成交对照 · 不合并资产</h3>
   <div class="scroll"><table><thead><tr><th>客户端订单</th><th>外部状态</th><th>本地数量</th><th>本地均价</th><th>外部数量</th><th>外部均价（美元）</th></tr></thead>
   <tbody><tr v-for="r in data.broker" :key="r.client_id"><td>{{r.client_id}}</td><td>{{r.status}}</td><td>{{r.local_qty}}</td><td>{{usd(r.local_avg)}}</td><td>{{r.receipt.filled_qty??'—'}}</td><td>{{r.receipt.filled_avg_price??'—'}}</td></tr></tbody></table></div></template>
  </template>
  <template v-if="section==='行情与决策'">
   <p>实时推送按部分市场口径显示，延迟综合逐笔量单列。模型沿用日线推理周期。监控缺口 {{info?.coverage.uncovered.join('、')||'无'}}</p>
   <div class="scroll"><table><thead><tr><th>代码</th><th>价格 / 中价</th><th>买价</th><th>卖价</th><th>来源</th><th>价格时间 · 美东</th><th>接收延迟</th><th>逐笔股数</th><th>延迟 SIP 股数</th><th>SIP 时间</th><th>上涨概率</th><th>预期收益</th><th>建议股数变化</th><th>原因</th><th>操作</th></tr></thead>
   <tbody><tr v-for="s in new Set([...book.watch,...Object.keys(book.quotes)])" :key="s"><td>{{s}}</td><td>{{usd(book.quotes[s]?.price)}}</td><td>{{usd(book.quotes[s]?.bid)}}</td><td>{{usd(book.quotes[s]?.ask)}}</td><td>{{book.quotes[s]?.feed||'无行情'}} {{book.quotes[s]?.halted?'停牌':book.quotes[s]?.stale?'过期':''}}</td><td>{{time(book.quotes[s]?.at)}}</td><td>{{book.quotes[s]?.received?book.quotes[s].received-book.quotes[s].at+' ms':'—'}}</td><td>{{book.quotes[s]?.volume||'—'}}</td><td>{{book.quotes[s]?.sip_size??'—'}}</td><td>{{time(book.quotes[s]?.sip_at)}}</td><td>{{pct(book.signals[s]?.probability)}}</td><td>{{pct(book.signals[s]?.expected_return)}}</td><td>{{book.signals[s]?.delta??'—'}}</td><td>{{book.signals[s]?.reason||'等待有效预测'}}</td><td><button class="link" v-if="book.signals[s]" @click="detail=book.signals[s]">依据</button> <button v-if="editable&&book.mode==='assisted'&&book.signals[s]?.approved&&!book.signals[s].accepted" @click="act('accept',s)">接受建议</button></td></tr></tbody></table></div>
  </template>
  <template v-if="section==='流水'">
   <div class="row"><select aria-label="筛选流水" v-model="kind" @change="history()"><option value="">所有事件</option><option v-for="v in ['DECISION','FILL','PARTIALLY_FILLED','CANCELLED','EXPIRED','RISK_REJECTED','WAIT','REVIEW','TRIGGER','FREEZE','RELEASE','SETTLED','DEPOSIT','WITHDRAWAL','OUTCOME']" :key="v">{{v}}</option></select><button v-if="oid||before" class="link" @click="history()">返回最新</button><span>共 {{book.seq}} 条事件 · 上次对账 {{time(book.checked)}}</span></div>
   <div class="scroll"><table><thead><tr><th>序号</th><th>业务时间 · 美东</th><th>事件</th><th>代码</th><th>成交股数</th><th>成交价</th><th>成本</th><th>已实现盈亏</th><th>现金变动</th><th>变动后</th><th>原因</th><th>记录</th></tr></thead>
   <tbody><tr v-for="r in data.events" :key="r.seq"><td>{{r.seq}}</td><td>{{time(r.at)}}</td><td>{{r.kind}}</td><td>{{r.symbol||'—'}}</td><td>{{r.kind==='FILL'?r.quantity:'—'}}</td><td>{{usd(r.price)}}</td><td>{{usd(r.cost)}}</td><td>{{usd(r.realized)}}</td><td>{{usd(r.before!=null?r.delta:undefined)}}</td><td>{{usd(r.after)}}</td><td>{{r.reason||'—'}}</td><td><button class="link" @click="detail=r">详情</button> <button v-if="r.order_id" class="link" @click="kind='';history(r.order_id)">时间线</button></td></tr></tbody></table></div>
   <button class="plain" v-if="data.events.length===100" @click="history(oid,data.events[99].seq)">更早记录</button>
  </template>
  <template v-if="section==='净值与复盘'">
   <h3>日结净资产 · USD</h3>
   <template v-if="data.days.length>1"><svg viewBox="0 0 900 112" width="100%" role="img" aria-label="日结净资产走势"><polyline :points="chart" stroke="#239b89" fill="none" stroke-width="2.5"/></svg>
   <div class="top"><span>{{data.days[0].day}} · {{usd(data.days[0].nav)}}</span><span>{{data.days.at(-1)?.day}} · {{usd(data.days.at(-1)?.nav)}}</span></div></template>
   <p v-else>至少两个日结点后绘制净值曲线。</p>
   <p>已平仓 {{book.closed}} 次　佣金 {{usd(book.fees)}}　价差 {{usd(book.spread)}}　滑点 {{usd(book.slippage)}}　冲击 {{usd(book.impact)}}　<button class="link" @click="kind='REVIEW';history()">逐笔复盘</button></p>
   <div class="scroll"><table><thead><tr><th>交易日</th><th>净值</th><th>当日盈亏</th><th>已实现</th><th>浮动</th><th>回撤</th><th>累计成本</th></tr></thead><tbody><tr v-for="d in [...data.days].reverse()" :key="d.seq"><td>{{d.day}}</td><td>{{usd(d.nav)}}</td><td>{{usd(d.today)}}</td><td>{{usd(d.realized)}}</td><td>{{usd(d.unrealized)}}</td><td>{{pct(d.current_dd)}}</td><td>{{usd(d.cost)}}</td></tr></tbody></table></div>
   <p>研究反馈（只供复核）</p><div class="scroll"><table><thead><tr><th>事件序号</th><th>反馈目标</th></tr></thead><tbody><tr v-for="f in data.feedback" :key="f.seq+f.destination"><td>{{f.seq}}</td><td>{{f.destination}}</td></tr></tbody></table></div>
  </template>
  <template v-if="section==='账户对照'">
   <p>各账户单独记账。请核对资金、时段与成本口径后比较。</p>
   <div class="scroll"><table><thead><tr><th>名称</th><th>环境</th><th>策略</th><th>模型</th><th>状态</th><th>初始资金</th><th>结算</th><th>净资产</th><th>盈亏</th><th>成本</th><th>回撤</th></tr></thead><tbody><tr v-for="a in info?.accounts" :key="a.id"><td><button class="link" @click="load(a.id)">{{a.name}}</button></td><td>{{modes[a.mode]}}</td><td>{{a.strategy}}</td><td>{{a.model||'—'}}</td><td>{{states[a.status]}}</td><td>{{usd(a.initial)}}</td><td>T+{{a.lag}}</td><td>{{usd(a.nav)}}</td><td>{{usd(a.pnl)}}</td><td>{{usd(a.cost)}}</td><td>{{pct(a.current_dd)}}</td></tr></tbody></table></div>
  </template>
 </section>
 <div v-if="detail" class="drawer" @click.self="detail=undefined"><div class="sheet" role="dialog" aria-label="事件详情"><div class="top"><h2>模拟交易记录</h2><button @click="detail=undefined">关闭</button></div>
 <div class="scroll"><table><thead><tr><th>字段</th><th>存档值</th></tr></thead><tbody><tr v-for="(v,k) in detail" :key="k"><td>{{k}}</td><td>{{typeof v==='object'?JSON.stringify(v):v}}</td></tr></tbody></table></div></div></div>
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
.sim .drawer{position:fixed;inset:0;background:#06162888;display:flex;justify-content:end;z-index:200}
.sim .sheet{width:min(680px,100%);background:var(--panel,#fff);overflow:auto}
.sim .sheet .scroll{max-height:80vh}
.sim .danger{background:#a62930;color:white}
</style>
