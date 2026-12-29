<script setup lang="ts">
import {ref,computed,onMounted,onBeforeUnmount} from 'vue'
import Drawer from './Drawer.vue'
import EquityChart from './EquityChart.vue'
import {money,pct,tone,when,type Api,type Metrics,type Period} from './research'

type Rule={legs:string[],mode:string,stop:number,profit:number,trail:number,days:number,interval:number,threshold:number,weight:number,edge:number,allocation:string,staged:boolean,dynamic:boolean,regimes:string[]}
type Item={name:string,code:string,rule:Rule,revision:number,enabled:boolean}
type Job={id:string,sid:string,state:string,created:string,note:string,elapsed:number}
type Summary={presets:Item[],versions:Item[],runs:Job[],regimes:string[],sources:{snapshot:string,symbols:string[],start:string,end:string}[],policy:{enabled:boolean,version:number},limits:Record<string,number>,profit_feedback:{id:string,task:string,created:string,strategy:string}[]}
type Reference={run:string,version:number}
type Account={id:string,name:string,model:string,version:number,status:string,candidates:Reference[],rotation?:{state:string,days:number,reason:string,stable?:Reference,candidate?:Reference,comparison?:{interval:{low:number}}}}
type Rotation={sessions:number,accounts:Account[]}
type Phase='validation'|'shadow'
type Performance=Metrics&{exposure:number,cvar:number,realized:number,unrealized:number,win_rate:number,turnover:number}
type Book={nav:number[],metrics:Performance,frozen:boolean,triggers:Record<string,number>,regimes:Record<string,{days:number,net:number}>}
type Result={id:string,name:string,rule:Rule,validation:Book,shadow:Book,stress:Metrics,neighbor:Metrics,validation_result:{blockers:string[],interval:{low:number,high:number}}}
type Study={results:Record<string,Result>,meta:{snapshot:string,source:string},capital:number,fee:number,bps:number,selected:string,generated:number,qualified:number,windows:Record<Phase,string[]>,search:{id:string,rule:Rule,generation:number,score:number,change:string,metrics:Performance}[],runtime:{seconds:number,memory_mb:number,rust:boolean},attempts:number,config:{lineage?:{run:string},plan:{population:number,generations:number}},delta:Record<Phase,{net_return:number,max_drawdown:number}>}
type Signal={symbol:string,sector:string,held:number,target:number,quantity:number,rank:number,reference:number,gross:number|null,score:number|null,cost:number,profit:number|null,floor:number,peak:number,risk:number,action:string,reason:string,inputs:Record<string,number>,hits:string[]}
type Trace={dates:string[],record:{day:string,time:string,expiry:string,regime:string[],nav:number,cash:number,unsettled:number,brake:string,drawdown:number,model:string,rule:string,rows:Signal[]},trades:{decision:string,day:string,symbol:string,quantity?:number,price_cents?:number,pnl?:number,reason:string,trigger:string,status:string}[]}

const props=defineProps<{api:Api,editable:boolean,seed:string}>()
const base='strategies',data=ref<Summary>(),study=ref<Study>(),trace=ref<Trace>(),detail=ref<Signal>()
const tab=ref('策略对比'),key=ref('adaptive'),phase=ref<Phase>('shadow'),jid=ref(''),error=ref(''),busy=ref(false)
type Review={policy:string,historical_drift:string,score:{profitability_score:number,available_points:number},trades:{count:number,expectation:number|null,ci:number[]|null},decision:{validation_status:string,layers:{layer:string,name:string,status:string,reasons:string[],recommendation:string|null}[]}}
const review=ref<Review>()
const rotation=ref<Rotation>()
const transitions:Record<string,string>={observing:'前瞻竞争',rejected:'已落选',promoted:'已升级',rolled_back:'已回退',suspended:'已暂停'}
async function loadRotation(){rotation.value=await props.api<Rotation>(base+'/rotation')}
function enroll(a:Account,c:Reference){
 guard(async()=>{
   await props.api(base+'/rotation/'+a.id,{method:'POST',headers:{'Idempotency-Key':crypto.randomUUID()},body:JSON.stringify({incumbent:a.model,candidate:c.run,version:c.version})})
   await loadRotation()
 })
}
const drift:Record<string,string>={NORMAL:'正常',WATCHLIST:'观察',DEGRADED:'衰减',SUSPENDED:'暂停',RETIRED:'淘汰',INSUFFICIENT_EVIDENCE:'证据不足'}
function inspect(){guard(async()=>{review.value=await props.api<Review>(base+'/runs/'+jid.value+'/review?key='+key.value)})}
const draft=ref<Item>(),history=ref<Item[]>(),plan=ref({snapshot:'',population:6,generations:3,seconds:300,patience:2,horizon:20,objective:'balanced',retry_once:false,pool:['ma','momentum','multi','revert','adaptive','quiet'],champions:[] as string[]})
const total=computed(()=>plan.value.population*plan.value.generations*(plan.value.retry_once?2:1))
const names=computed(()=>Object.fromEntries((data.value?.presets||[]).map(v=>[v.code,v.name])))
const latest=computed(()=>Object.values(Object.fromEntries((data.value?.versions||[]).map(v=>[v.code,v]))))
const active=computed(()=>data.value?.runs.find(v=>['queued','running','paused'].includes(v.state)))
const result=computed(()=>study.value?.results[key.value])
const day=computed(()=>trace.value?.record)
const periods=computed<Period|undefined>(()=>{
 if(!study.value||!result.value)return
 const section=phase.value,books:Period['strategies']={}
 const add=(id:string,k:string)=>{const book=study.value!.results[k][section];books[id]={...book,nav:book.nav.map(n=>n/100)}}
 add('ensemble',key.value)
 if(key.value!=='hold')add('equal','hold')
 return {dates:study.value.windows[section],strategies:books}
})
const fields=[['stop','固定止损 bp',100,800],['profit','止盈 bp',200,4000],['trail','移动保护 bp',100,1500],['weight','单股目标 bp',100,1000],['threshold','AI 概率 %',50,85],['edge','净收益下限 bp',0,500],['days','最长持有日',5,126],['interval','调仓间隔日',1,21]] as const
const labels:Record<string,string>={done:'已完成',failed:'失败',running:'计算中',paused:'已暂停',queued:'排队',cancelled:'已取消',filled:'已成交',partial_cancelled:'部分成交撤余',rejected:'拒绝'}
const dollars=(x?:number|null)=>x==null?'—':money(x/100)
const legs=(r:Rule)=>r.legs.map(k=>names.value[k]).join(r.mode==='all'?' 且 ':' 或 ')
async function guard(f:()=>Promise<void>){
 if(busy.value)return
 busy.value=true;error.value=''
 try{await f()}catch(e){error.value=(e as Error).message}finally{busy.value=false}
}
async function readDay(date=''){
 trace.value=undefined
 trace.value=await props.api<Trace>(base+'/runs/'+jid.value+'/trace?key='+key.value+'&phase='+phase.value+'&day='+date)
}
async function open(id:string){
 trace.value=undefined;study.value=undefined;detail.value=undefined;review.value=undefined;jid.value=id
 study.value=await props.api<Study>(base+'/runs/'+id)
 if(!study.value.results[key.value])key.value='adaptive'
 if(['信号与仓位','执行追溯'].includes(tab.value))await readDay()
}
async function refresh(){
 const previous=active.value?.id
 const s=await props.api<Summary>(base)
 data.value=s
 if(tab.value==='模拟竞争')await loadRotation()
 if(!plan.value.snapshot)plan.value.snapshot=s.sources.find(v=>v.snapshot===props.seed)?.snapshot||s.sources[0]?.snapshot||''
 const done=s.runs.find(v=>v.state==='done')
 if(done&&(!study.value||previous===done.id))await open(done.id)
}
let timer:number
onMounted(()=>{guard(refresh);timer=window.setInterval(()=>{if(active.value&&active.value.state!=='paused')guard(refresh)},3200)})
onBeforeUnmount(()=>clearInterval(timer))
function post(path:string,body:unknown={}){
 return guard(async()=>{await props.api(base+'/'+path,{method:'POST',body:JSON.stringify(body)});draft.value=undefined;history.value=undefined;await refresh()})
}
function edit(v:Item,copy=false){
 draft.value={code:copy?'':v.code,revision:copy?0:v.revision,name:v.name+(copy?' 副本':''),enabled:copy||v.enabled,rule:JSON.parse(JSON.stringify(v.rule))}
}
function choose(t:string,k=key.value,p=phase.value,date=''){
 guard(async()=>{tab.value=t;key.value=k;phase.value=p;if(t==='模拟竞争')await loadRotation();if(['信号与仓位','执行追溯'].includes(t))await readDay(date)})
}
</script>
<template>
<div class="strategy-center">
 <section class="card">
  <div class="top"><h2>策略研究与验证</h2><div class="row"><button class="plain" :disabled="busy" @click="guard(refresh)">刷新</button><button v-if="editable" @click="choose('生成与调度')">生成策略</button></div></div>
  <div v-if="data" class="facts"><span>系统预置<b>{{data.presets.length}}</b></span><span>自定义版本组<b>{{latest.length}}</b></span><span>本轮自动生成<b>{{study?.generated??'—'}}</b></span><span>本轮通过验证<b>{{study?.qualified??'—'}}</b></span><span>研究任务<b>{{active?labels[active.state]:'空闲'}}</b></span></div>
  <p v-if="active" role="status">{{active.note}} · {{active.sid}}</p>
  <div class="tabs row" aria-label="策略中心导航"><button v-for="t of ['策略对比','策略库','生成与调度','信号与仓位','执行追溯','进化记录','模拟竞争']" :key="t" :disabled="busy" :aria-pressed="tab===t" @click="choose(t)">{{t}}</button></div>
  <p v-if="error" role="alert" class="alert">{{error}}</p>
  <small v-if="busy" role="status">正在读取研究记录…</small>
 </section>
 <template v-if="data">
 <section v-if="tab==='策略库'" class="card">
  <div class="top"><h2>规则与版本</h2><button v-if="editable" @click="edit(data.presets[1],true)">新建策略</button></div>
  <p>每次保存会新增版本。停用影响后续研究，恢复旧规则也会保留历史决策。止损、止盈及仓位采用基点，100 bp 等于 1%。</p>
  <div class="scroll"><table><thead><tr><th>策略</th><th>版本</th><th>构件</th><th>单股目标</th><th>止损 / 止盈</th><th>移动保护</th><th>调仓 / 持有日</th><th>操作</th></tr></thead>
  <tbody><tr v-for="v in [...latest,...data.presets]" :key="v.code"><td>{{v.name}}</td><td>{{v.revision?'V'+v.revision+(v.enabled?' 已启用':' 已停用'):'预置'}}</td><td>{{legs(v.rule)}}</td><td>{{pct(v.rule.weight/10000)}}</td><td>{{v.rule.stop}} / {{v.rule.legs[0]==='hold'?'—':v.rule.profit}}</td><td>{{v.rule.trail}}</td><td>{{v.rule.interval}} / {{v.rule.legs[0]==='hold'?'—':v.rule.days}}</td>
  <td><button v-if="editable" class="link" @click="edit(v,true)">复制</button> <button v-if="v.revision&&editable" class="link" @click="edit(v)">编辑</button> <button v-if="v.revision" class="link" @click="history=data.versions.filter(x=>x.code===v.code).reverse()">版本</button></td></tr></tbody></table></div>
 </section>
 <section v-else-if="tab==='生成与调度'" class="card">
  <h2>生成、回测与竞争验证</h2>
  <p>选择逐日成分快照。每轮按滚动窗口训练方向和收益模型，只用搜索段改进规则。每轮最多 48 个新候选。历史模拟不授予交易权限。</p>
  <form v-if="editable" @submit.prevent="post('runs',plan)">
   <div class="row"><label>日线股票池 <select v-model="plan.snapshot" required><option v-for="s of data.sources" :value="s.snapshot">{{s.start}} 至 {{s.end}} · {{s.symbols.length-1}} 股 · {{s.snapshot}}</option></select></label>
   <label>优化目标 <select v-model="plan.objective"><option value="balanced">收益与回撤</option><option value="defensive">优先控制回撤</option><option value="low_turnover">低换手</option></select></label>
   <label>预测周期 <select v-model.number="plan.horizon"><option v-for="n in [5,10,20]" :value="n">{{n}} 日</option></select></label></div>
   <div class="row"><label>每代候选 <input required type="number" min="2" max="16" v-model.number="plan.population"/></label><label>最大代数 <input required type="number" min="1" max="8" v-model.number="plan.generations"/></label><label>无改进停止代数 <input required type="number" min="1" max="8" v-model.number="plan.patience"/></label><label>时限（秒） <input required type="number" min="20" max="1800" v-model.number="plan.seconds"/></label></div>
   <details><summary>搜索构件 {{plan.pool.length}} 项 · 自定义对照 {{plan.champions.length}} 项</summary><div class="row"><label v-for="v in data.presets.slice(1)"><input type="checkbox" v-model="plan.pool" :value="v.code"/> {{v.name}}</label></div>
   <div class="row"><label v-for="v in latest.filter(x=>x.enabled)"><input type="checkbox" v-model="plan.champions" :value="v.code"/> {{v.name}} V{{v.revision}}</label></div></details>
   <p v-if="!data.sources.length">没有符合条件的快照。<a href="#/snapshots">查看数据快照</a></p>
   <label><input type="checkbox" v-model="plan.retry_once"/> 未晋级时自动续研一次，沿用搜索段优胜规则作对照。合计最多 {{total}} 个候选，每轮单独计时。</label>
   <p v-if="total>48||plan.pool.length<2">请选择至少两个构件，并将总候选数控制在 48 个以内。</p>
   <div class="row"><button :disabled="busy||!!active||!plan.snapshot||total>48||plan.pool.length<2">启动研究</button>
   <button class="plain" type="button" :disabled="busy||(!plan.snapshot&&!data.policy.enabled)" @click="post('schedule',{version:data.policy.version,enabled:!data.policy.enabled,plan:data.policy.enabled?null:plan})">{{data.policy.enabled?'关闭自动研究':'随新增快照自动研究'}}</button></div>
   <small>自动研究只跟随已登记快照及其追加链，每个快照启动一组。暂停后恢复会用同一参数重算，累计用时受限。</small>
  </form>
  <div class="scroll"><table><thead><tr><th>创建时间</th><th>输入快照</th><th>状态</th><th>进度</th><th>用时（秒）</th><th>操作</th></tr></thead>
  <tbody><tr v-for="j in data.runs"><td>{{when(j.created)}}</td><td>{{j.sid}}</td><td>{{labels[j.state]}}</td><td>{{j.note}}</td><td>{{j.elapsed.toFixed(1)}}</td><td>
   <button v-if="j.state==='done'" class="link" @click="guard(async()=>{tab='策略对比';await open(j.id)})">查看</button>
   <template v-if="editable&&active?.id===j.id"><button class="link" @click="post('runs/'+j.id+(j.state==='paused'?'/continue':'/pause'))">{{j.state==='paused'?'恢复':'暂停'}}</button> <button class="link" @click="post('runs/'+j.id+'/cancel')">取消</button></template>
  </td></tr></tbody></table></div>
 </section>
 <section v-else-if="tab==='模拟竞争'" class="card">
  <h2>模拟版本竞争与自动回退</h2>
  <template v-if="rotation">
   <p>登记后比较未来 {{rotation.sessions}} 个交易日。只有同股票池且已通过模拟准入的模型可参与。扣费超额收益下界为正、回撤未扩大且账户正常时自动切换。失效后只回退到仍合格的稳定版本。</p>
   <div class="scroll"><table><thead><tr><th>自动模拟账户</th><th>当前版本</th><th>竞争状态</th><th>前瞻日数</th><th>候选版本</th><th>稳定版本</th><th>超额下界</th><th>原因</th><th>操作</th></tr></thead>
    <tbody><tr v-if="!rotation.accounts.length"><td colspan="9">暂无自动模拟账户，历史研究不会自动获得模拟准入。</td></tr>
    <tr v-for="a in rotation.accounts" :key="a.id">
     <td>{{a.name}}</td><td :title="a.model">{{a.model.slice(0,10)}} · V{{a.version}}</td>
     <td>{{a.rotation?transitions[a.rotation.state]:'未登记'}}</td><td>{{a.rotation?.days||0}} / {{rotation.sessions}}</td>
     <td :title="a.rotation?.candidate?.run">{{a.rotation?.candidate?.run.slice(0,10)||'—'}}</td><td :title="a.rotation?.stable?.run">{{a.rotation?.stable?.run.slice(0,10)||'—'}}</td>
     <td>{{a.rotation?.comparison?pct(a.rotation.comparison.interval.low,true):'—'}}</td><td>{{a.rotation?.reason||'—'}}</td>
     <td><template v-if="editable&&a.status==='NORMAL'&&a.rotation?.state!=='observing'&&a.candidates.length"><button v-for="c in a.candidates" :key="c.run" type="button" :disabled="busy" class="link" :title="c.run" @click="enroll(a,c)">登记 {{c.run.slice(0,10)}} · V{{c.version}}</button></template><span v-else>—</span></td>
    </tr></tbody></table></div>
   <h3>模拟交易与盈利验证反馈</h3>
   <div class="scroll"><table><thead><tr><th>登记时间</th><th>策略</th><th>复核事项</th></tr></thead>
    <tbody><tr v-if="!data.profit_feedback.length"><td colspan="3">暂无待复核事项</td></tr><tr v-for="entry in data.profit_feedback" :key="entry.id"><td>{{when(entry.created)}}</td><td>{{entry.strategy}}</td><td>{{entry.task}}</td></tr></tbody></table></div>
  </template>
 </section>
 <section class="card" v-else-if="!study||!result"><h2>暂无已完成的策略研究</h2><p>在“生成与调度”选择合规日线，完成后可核对策略表现、成交与演化过程。</p></section>
 <template v-else>
 <section class="card">
  <div class="top"><div class="row"><label>研究批次 <select :disabled="busy" :value="jid" @change="guard(()=>open(($event.target as HTMLSelectElement).value))"><option v-for="j in data.runs.filter(x=>x.state==='done')" :value="j.id">{{when(j.created)}} · {{j.id.slice(0,8)}}</option></select></label>
  <label>策略 <select :disabled="busy" :value="key" @change="choose(tab,($event.target as HTMLSelectElement).value)"><option v-for="(v,k) in study.results" :value="k">{{v.name}}</option></select></label></div>
  <div class="tabs"><button :aria-pressed="phase==='validation'" @click="choose(tab,key,'validation')">滚动验证</button><button :aria-pressed="phase==='shadow'" @click="choose(tab,key,'shadow')">历史模拟</button></div></div>
  <p>{{study.windows[phase][0]}} 至 {{study.windows[phase].at(-1)}} · {{study.meta.snapshot}} · 初始 {{dollars(study.capital)}} USD · 单笔 {{dollars(study.fee)}} USD + 单边 {{study.bps}} bp</p>
  <p class="coral">{{result.name}} · {{result.validation_result.blockers.join('。')}}。</p>
  <button class="link" :disabled="busy" @click="inspect">查看盈利验证与衰减诊断</button>
 </section>
 <template v-if="tab==='策略对比'">
 <section class="card"><h2>相同约束下的策略表现</h2>
 <div class="scroll"><table><thead><tr><th>策略</th><th>交易净收益</th><th>最大回撤</th><th>夏普</th><th>尾部均值</th><th>平均仓位</th><th>成交</th><th>交易成本 USD</th><th>压力收益¹</th><th>验证增益下界</th><th>复核</th></tr></thead>
 <tbody><tr v-for="(v,k) in study.results" :key="k" :class="{chosen:key===k}"><td><button class="link" @click="choose(tab,String(k))">{{v.name}}</button></td><td :class="tone(v[phase].metrics.net_return)">{{pct(v[phase].metrics.net_return,true)}}</td><td>{{pct(v[phase].metrics.max_drawdown)}}</td><td>{{v[phase].metrics.sharpe?.toFixed(2)??'—'}}</td><td>{{pct(v[phase].metrics.cvar)}}</td><td>{{pct(v[phase].metrics.exposure)}}</td><td>{{v[phase].metrics.trades}}</td><td>{{money(v[phase].metrics.fee_usd+v[phase].metrics.impact_usd)}}</td><td>{{pct(v.stress.net_return)}}</td><td>{{pct(v.validation_result.interval.low)}}</td><td><button class="link" @click="choose('信号与仓位',String(k))">逐日信号</button></td></tr></tbody></table></div>
 <small>¹ 验证段采用三倍佣金与滑点、半数容量。增益下界为验证段相对持有基准的多重检验校正值。所有结果均为历史研究，未计未核验的运营费用。</small>
 </section>
 <EquityChart v-if="periods" :key="key+phase+jid" :period="periods" :labels="{ensemble:result.name,equal:'买入持有'}"/>
 <section class="card"><h2>{{result.name}} · 市场状态与退出归因</h2><div class="facts"><span v-for="(r,k) of result[phase].regimes">{{k}} · {{r.days}} 日<b>{{pct(r.net,true)}}</b></span></div><p>{{Object.entries(result[phase].triggers).map(([k,n])=>k+' '+n+' 笔').join(' · ')||'无成交'}}</p></section>
 </template>
 <section v-else-if="tab==='进化记录'" class="card">
 <p>候选相对{{study.config.lineage?'上轮候选 '+study.config.lineage.run.slice(0,8):'AI 动态风控'}}的收益差 {{pct(study.delta[phase].net_return,true)}}，回撤差 {{pct(study.delta[phase].max_drawdown,true)}}。累计校正 {{study.attempts}} 次。重复使用历史区间不提供独立终检证据。</p>
 <button v-if="editable&&!study.qualified&&!study.config.lineage&&study.config.plan.population*study.config.plan.generations<=24" :disabled="busy||!!active" @click="post('runs/'+jid+'/extend')">按原预算续研一次</button>
 <h2>候选谱系与搜索段表现</h2><p>搜索用时 {{study.runtime.seconds.toFixed(1)}} 秒 · 结束时内存 {{study.runtime.memory_mb}} MB · {{study.runtime.rust?'Rust':'Python'}} 账本风控。高亮为进化候选，晋级状态以独立验证结果为准。</p>
 <div class="scroll"><table><thead><tr><th>代数</th><th>版本</th><th>规则组合</th><th>改进方向</th><th>评分</th><th>净收益</th><th>回撤</th><th>换手倍数</th><th>止损 / 止盈 bp</th><th>操作</th></tr></thead>
 <tbody><tr v-for="v in study.search" :class="{chosen:v.id===study.selected}"><td>{{v.generation||'对照'}}</td><td>{{v.id}}</td><td>{{legs(v.rule)}}</td><td>{{v.change}}</td><td>{{v.score.toFixed(4)}}</td><td>{{pct(v.metrics.net_return)}}</td><td>{{pct(v.metrics.max_drawdown)}}</td><td>{{v.metrics.turnover.toFixed(2)}}</td><td>{{v.rule.stop}} / {{v.rule.profit}}</td><td><button v-if="editable" class="link" @click="edit({name:'候选 '+v.id.slice(0,6),rule:v.rule,enabled:true,revision:0,code:''},true)">另存</button></td></tr></tbody></table></div>
 </section>
 <section v-else-if="tab==='信号与仓位'&&day&&trace" class="card">
 <div class="top"><h2>{{day.regime.join(' · ')}} {{day.brake}}</h2><label>决策日 <select :value="day.day" :disabled="busy" @change="choose(tab,key,phase,($event.target as HTMLSelectElement).value)"><option v-for="v in trace.dates">{{v}}</option></select></label></div>
 <div class="facts"><span>净资产 USD<b>{{dollars(day.nav)}}</b></span><span>可用现金 USD<b>{{dollars(day.cash-day.unsettled)}}</b></span><span>未结算 USD<b>{{dollars(day.unsettled)}}</b></span><span>总仓位<b>{{pct(day.rows.reduce((s,r)=>s+r.held*r.reference,0)/day.nav)}}</b></span><span>回撤<b>{{pct(day.drawdown)}}</b></span><span>持仓风险 / 净值<b>{{pct(day.rows.reduce((s,r)=>s+r.risk,0)/day.nav)}}</b></span></div>
 <p>{{day.time}} 决策 · {{day.expiry?'仅限 '+day.expiry+' 开盘':'区间末日，不生成订单'}} · 每股价格为 USD</p>
 <div class="scroll"><table><thead><tr><th>排名</th><th>证券</th><th>操作</th><th>决策原因</th><th>收盘</th><th>AI 上涨</th><th>AI 收益</th><th>预测回撤</th><th>因子分</th><th>当前股数</th><th>净变动</th><th>目标股数</th><th>成本</th><th>止盈</th><th>保护价</th><th>行业组</th></tr></thead>
 <tbody><tr v-for="r in day.rows"><td>{{r.rank}}</td><td><button class="link" @click="detail=r">{{r.symbol}}</button></td><td>{{r.action}}</td><td>{{r.reason}}</td><td>{{dollars(r.reference)}}</td><td>{{pct(r.inputs.prob)}}</td><td>{{pct(r.inputs.mu)}}</td><td>{{pct(r.inputs.tail)}}</td><td>{{pct(r.inputs.factor)}}</td><td>{{r.held}}</td><td>{{r.quantity}}</td><td>{{r.target}}</td><td>{{r.cost?dollars(r.cost):'—'}}</td><td>{{dollars(r.profit)}}</td><td>{{dollars(r.floor)}}</td><td>{{r.sector}}</td></tr></tbody></table></div>
 <small>点击证券查看因子和版本。无持仓时保护价仅为参考。未核验行业共享上限，历史相对成交量没有 SIP 认证。</small>
 </section>
 <section v-else-if="tab==='执行追溯'&&trace" class="card">
 <h2>历史委托与盈亏</h2><p>已实现 {{money(result[phase].metrics.realized)}} USD · 浮动 {{money(result[phase].metrics.unrealized)}} USD · 点击决策日还原当时的候选池。</p>
 <div class="scroll"><table><thead><tr><th>决策日</th><th>执行日</th><th>证券</th><th>触发条件</th><th>回报</th><th>成交股数</th><th>成交价格 USD</th><th>已实现 USD</th><th>拒绝原因</th></tr></thead><tbody><tr v-for="v in [...trace.trades].reverse()"><td><button class="link" @click="choose('信号与仓位',key,phase,v.decision)">{{v.decision}}</button></td><td>{{v.day}}</td><td>{{v.symbol}}</td><td>{{v.trigger}}</td><td>{{labels[v.status]}}</td><td>{{v.quantity??'—'}}</td><td>{{dollars(v.price_cents)}}</td><td>{{dollars(v.pnl)}}</td><td>{{v.reason||'—'}}</td></tr></tbody></table></div>
 </section>
 </template>
 <Drawer v-if="review" title="盈利验证与衰减诊断" @close="review=undefined">
 <h3>{{result?.name}} · {{review.decision.validation_status}}</h3>
 <p>盈利验证规则 {{review.policy}} · 已核验维度得分 {{review.score.profitability_score}} / {{review.score.available_points}} · 历史模拟末段状态 {{drift[review.historical_drift]}}</p>
 <p>验证段完整往返 {{review.trades.count}} 次 · 单次净期望 {{review.trades.expectation==null?'—':money(review.trades.expectation)}} USD · 区间 {{review.trades.ci?.map(x=>money(x)).join(' 至 ')||'证据不足'}}。股息仅计入账户净值。</p>
 <div class="scroll"><table><thead><tr><th>审查项</th><th>结论</th><th>证据缺口与风险</th><th>改进方向</th></tr></thead><tbody><tr v-for="layer in review.decision.layers" :key="layer.layer"><td>{{layer.name}}</td><td>{{layer.status}}</td><td>{{layer.reasons.join(' · ')||'—'}}</td><td>{{layer.recommendation||'—'}}</td></tr></tbody></table></div>
 <p>衰减诊断以历史区间计算，不会更改账户或准入状态。</p>
 </Drawer>
 <Drawer v-if="detail&&day" :title="detail.symbol+' · '+day.day" @close="detail=undefined">
 <p>{{detail.action}} · {{detail.reason}} · 命中 {{detail.hits.map(k=>names[k]).join('、')||'无'}} · 估计毛收益 {{pct(detail.gross)}} · 评分 {{detail.score?.toFixed(4)??'—'}}</p>
 <p>模型 {{day.model}} · 策略 {{day.rule}}</p>
 <div class="scroll"><table><thead><tr><th>时点输入</th><th>值</th></tr></thead><tbody><tr v-for="(v,k) of detail.inputs"><td>{{k}}</td><td>{{v?.toFixed(6)??'缺失'}}</td></tr></tbody></table></div>
 </Drawer>
 <Drawer v-if="draft" title="策略规则" @close="draft=undefined">
 <form @submit.prevent="post('versions',draft)">
 <div class="row"><label>名称 <input required maxlength="60" v-model="draft.name"/></label><label><input type="checkbox" v-model="draft.enabled"/> 启用研究</label><label>组合 <select v-model="draft.rule.mode"><option value="any">任一成立</option><option value="all">全部成立</option></select></label></div>
 <p>选择 1 至 4 个构件，持有基准只能单独使用。</p>
 <div class="row"><label v-for="v in data.presets"><input type="checkbox" :value="v.code" v-model="draft.rule.legs"/> {{v.name}}</label></div>
 <div class="row"><label v-for="[k,title,min,max] of fields">{{title}} <input required type="number" :min="min" :max="max" v-model.number="draft.rule[k]"/></label></div>
 <div class="row"><label>资金分配 <select v-model="draft.rule.allocation"><option value="equal">等额上限</option><option value="risk">风险预算</option><option value="inverse_vol">波动率倒数</option></select></label><label><input type="checkbox" v-model="draft.rule.dynamic"/> ATR 保护</label><label><input type="checkbox" v-model="draft.rule.staged"/> 分批进出</label></div>
 <p>适用市场，可多选。留空时遵循统一风险限制。</p>
 <div class="row"><label v-for="v in data.regimes"><input type="checkbox" :value="v" v-model="draft.rule.regimes"/> {{v}}</label></div>
 <p v-if="error" class="alert">{{error}}</p><button :disabled="busy">保存新版本</button>
 </form>
 </Drawer>
 <Drawer v-if="history" title="版本对比与恢复" @close="history=undefined">
 <div class="scroll"><table><thead><tr><th>版本</th><th>名称</th><th>规则</th><th>仓位 bp</th><th>止损 / 止盈</th><th>操作</th></tr></thead><tbody><tr v-for="(v,i) of history"><td>V{{v.revision}}</td><td>{{v.name}}</td><td>{{legs(v.rule)}}</td><td>{{v.rule.weight}}</td><td>{{v.rule.stop}} / {{v.rule.profit}}</td><td><button v-if="editable&&i" class="link" @click="post('versions',{...{code:v.code,name:v.name,rule:v.rule},revision:history[0].revision,restore:v.revision})">恢复为新版本</button></td></tr></tbody></table></div><p v-if="error" class="alert">{{error}}</p>
 </Drawer>
 </template>
</div>
</template>
<style scoped>
.strategy-center{display:grid;gap:14px;min-width:0;grid-template-columns:minmax(0,1fr)}
.strategy-center :deep(.row){flex-wrap:wrap;gap:10px 16px}
.strategy-center :deep(label){display:inline-flex;align-items:center;gap:6px;max-width:100%}
.strategy-center :deep(select){max-width:100%;min-width:0}
.strategy-center :deep(input[type=number]){width:85px}
.strategy-center :deep(form){display:grid;gap:16px;grid-template-columns:minmax(0,1fr)}
.strategy-center :deep(summary){cursor:pointer;margin-bottom:12px}
.strategy-center :deep(.equity .chart){height:260px}
</style>

