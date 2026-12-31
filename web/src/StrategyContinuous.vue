<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {onKpi} from "./workspaceActivity"
import {computed, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import {money, pct, pp, when, type Api} from './research'

type Version={id:string,study:string,blend:boolean}
type Action={blockers?:string[],day:string,event:string,version?:string,reason:string,study?:string,comparison?:{gain:number,interval:{low:number}}}
type Portfolio={id:string,mode:'observe'|'rehearsal',study:string,revision:number,enabled:number,note:string,
  sessions:number,active?:Version,backup?:Version,candidate?:Version,pending_version?:Version,
  request?:string,day?:string,events?:Action[],health?:string,reason?:string,failures:number,pair_days:number,comparison?:string,next_research:number}
type Holding={symbol:string,held:number,target:number,quantity:number,action:string,reason:string,reference:number,
  estimated_cost:number,expected_gain:number|null,risk_share:number|null,current_weight:number,target_weight:number,
  intents?:Record<string,{target:number,quantity:number,weight:number,reason:string}>}
type Result={nav:number,exposure:number,fees:number,daily_return:number}
type Day={day:string,due?:string,device:string,regime:string[],health:string,reason:string,
  budgets:Record<string,number>,sleeves:Record<string,Result>,base?:Result,candidate?:Result,
  windows:Record<string,{net:number,excess:number,drawdown:number,sharpe:number|null,cost:number,win_rate:number|null,sells:number,exposure:number}>,
  managed:Result&{version:string,cash:number,drawdown:number,available:number,unsettled:number,receivable:number,orders:number,guards:number,
  risk?:{volatility:number,beta:number,stress:number},rebalance:string[],rows:Holding[],brake:string,
  fills:{decision:string,symbol:string,quantity?:number,price_cents?:number,fee_cents?:number,impact_cents?:number,pnl?:number,reason:string,status:string}[]}}
type Detail={record:Day,curve:{day:string,nav:number}[],head:string,initial:number}
type Mode=Portfolio['mode']
type Issue={message:string,page:string}
type Context={studies:{id:string,created:string,sid:string}[],checked:string,device?:string,selected?:string,end?:string,names:Record<string,string>,
 rules:{minimum_gain:number,windows:number[],forward_days:number},runtime_issues:Issue[],
 modes:Record<Mode,{ready:boolean,existing?:string,issues:Issue[]}>}
const props=defineProps<{api:Api,study?:string,portfolio?:string,editable:boolean,controlPanel?:boolean,unavailable?:boolean,refreshKey?:number}>()
const url='strategies/continuous'
const modes:Mode[]=['rehearsal','observe']
const title={rehearsal:'历史演练',observe:'前瞻观察'}
const all=ref<Portfolio[]>([]),id=ref(props.portfolio||''),studyId=ref(props.study||''),context=ref<Context>()
const info=ref<Detail>(),seq=ref(0),busy=ref(false),error=ref(''),stale=ref(true),message=ref('')
const current=computed(()=>all.value.find(p=>p.id===id.value))
const day=computed(()=>info.value?.record),book=computed(()=>day.value?.managed)
const events=computed(()=>[...(current.value?.events||[])].reverse())
const labels:Record<string,string>={normal:'正常',warning:'预警',suspended:'暂停新增',retiring:'退出中',observing:'配对观察',
  diagnostic:'历史诊断',rejected:'拒绝',awaiting_cost:'等待费用',approved:'通过观察',promote:'切换',rollback:'回退',
  research:'发起研究',failed:'研究失败',expired:'研究过期',deferred:'暂缓',cancel:'撤销新增',filled:'已成交',partial_cancelled:'部分成交撤余'}
const links:Record<string,string>={sources:'数据来源',portfolio:'查看组合',plan:'模拟计划','runtime?tab=plan':'计划设置','runtime?tab=strategy':'策略调度','runtime?tab=schedule':'调度设置',risk:'风险控制'}
const cash=(x?:number|null)=>x==null?'—':'$'+money(x/100)
const short=(s?:string)=>s?.slice(0,10)||'—'
const locked=computed(()=>busy.value||stale.value||props.unavailable||!props.controlPanel||!props.editable)
const controlLink=computed(()=>'#/runtime?tab=portfolio'+(studyId.value?'&study='+studyId.value:'')+(id.value?'&book='+id.value:''))
const portfolioLink=computed(()=>'#/portfolio'+(studyId.value?'?study='+studyId.value:'')+(id.value?'&book='+id.value:''))
const progress=computed(()=>current.value?.mode==='observe'&&!!current.value.candidate)
const chart=computed(()=>{
 if(!info.value)return
 const points=info.value.curve.slice(0,seq.value||undefined)
 if(!points.length)return
 const initial=info.value.initial
 const low=Math.min(initial,...points.map(p=>p.nav)),high=Math.max(initial,...points.map(p=>p.nav))
 const y=(nav:number)=>high===low?72:132-(nav-low)/(high-low)*120
 return {first:points[0].day,last:points.at(-1)!.day,low,high,base:y(initial),single:points.length===1,firstY:y(points[0].nav),
   path:points.map((p,i)=>(i?'L':'M')+(i*1000/Math.max(1,points.length-1)).toFixed(2)+' '+y(p.nav).toFixed(2)).join(' ')}
})
const lifecycle=new AbortController()
function get<T>(path:string){return props.api<T>(path,{signal:AbortSignal.any([lifecycle.signal,AbortSignal.timeout(15000)])})}
async function work(fn:()=>Promise<void>,background=false){
  if(busy.value)return
  busy.value=true
  if(!background)message.value=''
  try {await fn();stale.value=false;error.value=''} catch(e){stale.value=true;error.value=(e as Error).message}
  finally {busy.value=false}
}
async function read(){
  info.value=undefined
  if(current.value?.sessions)info.value=await get<Detail>(url+'/'+id.value+(seq.value?'?seq='+seq.value:''))
}
async function refresh(poll=false){
  const prev=current.value
  if(id.value==='invalid'||studyId.value==='invalid')throw Error('链接中的研究或组合编号无效')
  const list=await get<Portfolio[]>(url)
  const selected=id.value?list.find(p=>p.id===id.value):studyId.value?list.find(p=>p.study===studyId.value):list[0]
  if(id.value&&!selected)throw Error('该组合不存在或当前身份无权查看')
  if(selected&&studyId.value&&selected.study!==studyId.value)throw Error('组合与研究编号不匹配，请从连续组合页重新选择')
  const study=selected?.study||studyId.value
  const ctx=await get<Context>('strategies/portfolio-context'+(study?'?study='+study:''))
  all.value=list;context.value=ctx
  studyId.value=ctx.selected||''
  if(studyId.value&&!ctx.studies.some(s=>s.id===studyId.value))throw Error('所选研究未封存或不可用')
  if(id.value!==(selected?.id||'')){id.value=selected?.id||'';seq.value=0}
  if(!poll||!info.value||prev?.sessions!==current.value?.sessions||prev?.id!==current.value?.id)await read()
}
function selectPortfolio(value:string){
  id.value=value;seq.value=0
  const item=current.value
  if(item)studyId.value=item.study
  info.value=undefined;context.value=undefined
  work(()=>refresh())
}
function selectStudy(value:string){
  studyId.value=value;seq.value=0;id.value=all.value.find(p=>p.study===value)?.id||''
  info.value=undefined;context.value=undefined
  work(()=>refresh())
}
function enroll(mode:Mode){
  if(locked.value||!context.value?.modes[mode].ready)return
  if(mode==='observe'&&!window.confirm('登记后将按新增日线运行独立虚拟组合，并可自动发起策略研究。确认登记？'))return
  work(async()=>{
    const m=await props.api<{id:string}>(url,{method:'POST',body:JSON.stringify({study:studyId.value,mode})})
    id.value=m.id;seq.value=0;info.value=undefined;await refresh()
    message.value=title[mode]+'已登记，等待后台日结。'
  })
}
function toggle(p:Portfolio){
  if(locked.value)return
  if(p.enabled&&p.mode==='observe'&&!window.confirm('停止新增将中断本轮前瞻配对。原持仓仍保留退出和保护管理，确认停止新增？'))return
  work(async()=>{
    await props.api(url+'/'+p.id,{method:'POST',body:JSON.stringify({revision:p.revision,enabled:!p.enabled})})
    await refresh()
    message.value='组合设置已更新'
  })
}

watch(()=>props.refreshKey,()=>work(()=>refresh()))
onMounted(()=>{work(()=>refresh())})
onBeforeUnmount(()=>{lifecycle.abort()})
onKpi(['strategy', 'profit'],()=>work(()=>refresh(true),true))
</script>

<template>
<div class="wf-stack">
 <section class="card">
  <div class="wf-tools">
   <h2>{{controlPanel?'组合管理':'运行与日结'}}</h2>
   <div class="row">
    <a class="wf-nav" v-if="controlPanel" :href="portfolioLink">查看组合日结</a>
    <a class="wf-nav" v-else-if="editable" :href="controlLink">控制面板 · 组合管理</a>
    <button class="plain" :disabled="busy" @click="work(()=>refresh())">刷新组合</button>
   </div>
  </div>
  <p v-if="error" role="alert" class="alert">核验失败 · {{error}}。已显示的记录可能过期，请刷新组合。<a v-if="study||portfolio" href="#/portfolio" class="link">返回组合列表</a></p>
  <p v-if="message&&!error" role="status" class="wf-ok">{{message}}</p>
  <p v-if="!context&&busy" role="status">正在核验研究签章与运行条件…</p>
  <template v-if="context">
   <div class="wf-tools">
    <label>封存研究<select :value="studyId" :disabled="busy||!context.studies.length" @change="selectStudy(($event.target as HTMLSelectElement).value)">
     <option v-if="!context.studies.length" value="">暂无封存研究</option>
     <option v-for="s in context.studies" :key="s.id" :value="s.id">{{when(s.created)}} · {{short(s.id)}}</option>
    </select></label>
    <a v-if="context.end" class="wf-nav" :href="'#/strategy?study='+studyId">核对研究结果</a>
    <a v-else class="wf-nav" href="#/runtime?tab=strategy">前往策略调度</a>
   </div>
   <div class="wf-kicker"><span v-if="context.end">行情截至 {{context.end}} · 研究设备 {{context.device?.toUpperCase()||'未记录'}}</span><span>核验于 {{when(context.checked)}}</span></div>
   <p v-if="controlPanel" class="wf-muted">仅运行独立虚拟账本，不会向交易账户发单。{{editable?'':'当前为只读身份，登记和暂停需要研究权限。'}}</p>
   <p v-if="context.runtime_issues.length||unavailable" class="wf-risk">{{unavailable?'调度状态不可用':context.runtime_issues.map(i=>i.message).join(' · ')}}，日结可能暂停。</p>
   <div v-if="controlPanel||!current" class="wf-flow">
    <div v-for="mode in modes" :key="mode" class="wf-zone" :data-mode="mode">
     <div class="wf-tools"><h3>{{title[mode]}}</h3>
      <span :class="!context.modes[mode].existing&&context.modes[mode].issues.length?'wf-warn':'wf-ok'">{{context.modes[mode].existing?'已登记':context.modes[mode].ready?'可登记':'待满足条件'}}</span>
     </div>
     <p class="wf-muted">{{mode==='observe'?'只接受及时登记的新日线。配对观察满 '+context.rules.forward_days+' 日后，按收益、风险、跨行情表现和费用复核。':'按原始历史区间逐日重放，用于核对持仓和成交，不计入前瞻，也不能晋级。'}}</p>
     <ul v-if="!context.modes[mode].existing&&context.modes[mode].issues.length">
      <li v-for="i in context.modes[mode].issues" :key="i.message">{{i.message}}　<a :href="'#/'+i.page" class="link">{{links[i.page]}}</a></li>
     </ul>
     <div>
      <button v-if="context.modes[mode].existing" class="plain" :disabled="busy" @click="selectPortfolio(context.modes[mode].existing!)">查看已登记组合</button>
      <button v-else-if="controlPanel&&editable" :disabled="locked||!context.modes[mode].ready" @click="enroll(mode)">{{mode==='observe'?'登记前瞻与自动进化':'启动历史演练'}}</button>
     </div>
    </div>
   </div>
   <div v-if="all.length" class="wf-tools">
    <label>连续组合<select :value="id" :disabled="busy" @change="selectPortfolio(($event.target as HTMLSelectElement).value)">
     <option v-if="!current" value="">请选择已有组合</option>
     <option v-for="p in all" :key="p.id" :value="p.id">{{title[p.mode]}} · {{short(p.id)}} · {{p.day||'待运行'}}</option>
    </select></label>
    <button v-if="current&&controlPanel&&editable&&current.note!=='历史演练完成'" class="plain" :disabled="locked" @click="toggle(current)">{{current.enabled?(current.mode==='observe'?'停止新增':'暂停演练'):'继续运行'}}</button>
   </div>
   <p v-if="!current" class="wf-muted">{{all.length?'选定研究尚未关联可显示的组合。':'暂无组合。完成研究后可在控制面板登记。'}}</p>
   <template v-else>
    <div class="wf-kicker" role="status"><b>{{title[current.mode]}}</b><span>{{current.sessions}} 个交易日</span><span>{{current.enabled?current.note:current.mode==='observe'?'已停止新增，保留退出管理':'已暂停演练'}}</span><span v-if="current.day">最近日结 {{current.day}}</span></div>
    <p v-if="current.note.startsWith('组合暂停')" class="wf-risk">{{current.note}}</p>
   </template>
  </template>
 </section>
 <section v-if="current?.active&&context" class="card">
  <div class="wf-tools"><h3>当前版本与前瞻进度</h3><span :class="current.health==='normal'?'wf-ok':'wf-warn'">{{labels[current.health||'']||'等待核验'}} · {{current.reason}}</span></div>
  <dl class="wf-stat">
   <div v-for="[k,v] in [['在用版本',current.active],['回退版本',current.backup],['待切换版本',current.pending_version],[current.mode==='observe'?'候选版本':'诊断版本',current.candidate]] as const" :key="k">
    <dt>{{k}}</dt><dd><a v-if="v" class="wf-nav" :title="v.id" :href="'#/strategy?study='+v.study">{{short(v.id)}}</a><span v-else>—</span></dd>
   </div>
  </dl>
  <p v-if="current.mode==='rehearsal'" class="wf-muted">历史记录不计入前瞻，不能触发晋级。</p>
  <template v-else>
   <div v-if="progress"><div class="wf-tools"><b>同窗配对 {{current.pair_days}} / {{context.rules.forward_days}} 日</b><span>最低净增益 {{pp(context.rules.minimum_gain)}} 个百分点</span></div>
    <progress aria-label="同期前瞻配对" :value="current.pair_days" :max="context.rules.forward_days"/>
   </div>
   <p v-if="current.pending_version" class="wf-risk">换版前需清零持仓、在途委托、保护指令、待结算资金和应收股息。</p>
   <p>连续失败 {{current.failures}} / 3 次 · {{current.comparison==='awaiting_cost'?'对照期已封存，等待费用凭据':current.request?'研究进行中 '+short(current.request):current.failures>=3?'已停止自动搜索':current.pending_version?'正在退出旧版本':progress?'等待配对期结束':!current.enabled?'自动研究暂停':'下次研究最早复评日为第 '+current.next_research+' 日'}}</p>
  </template>
  <div class="scroll" tabindex="0"><table aria-label="进化事件"><thead><tr><th>交易日</th><th>进化事件</th><th>版本或研究</th><th>净增益</th><th>增益下界</th><th>判断依据</th></tr></thead>
   <tbody><tr v-if="!events.length"><td colspan="6">暂无进化事件</td></tr>
   <tr v-for="(a,i) in events" :key="i"><td>{{a.day}}</td><td>{{labels[a.event]||a.event}}</td><td>{{a.version||a.study||'—'}}</td><td class="af-number">{{pct(a.comparison?.gain,true)}}</td><td class="af-number">{{pct(a.comparison?.interval.low,true)}}</td><td>{{a.reason}}</td></tr></tbody>
  </table></div>
  <details v-if="events.some(e=>e.blockers?.length)"><summary>查看候选未通过的具体条件</summary><template v-for="(e,i) in events" :key="i"><div v-if="e.blockers?.length" class="wf-zone"><b>{{e.day}} · {{short(e.version)}}</b><ul><li v-for="b in e.blockers" :key="b">{{b}}</li></ul></div></template></details>
 </section>
 <template v-if="!controlPanel&&context&&info&&day&&book">
  <section class="card">
   <div class="top"><h3>组合日结 · {{day.day}}</h3><label>交易日<select v-model.number="seq" :disabled="busy||stale" @change="work(read)"><option :value="0">最新日结</option><option v-for="(point,i) in info.curve" :key="point.day" :value="i+1">{{point.day}}</option></select></label></div>
   <p>决策版本 {{short(book.version)}} · {{day.device.toUpperCase()}} · {{day.regime.join(' / ')}} · {{day.due?'下个执行日 '+day.due:'演练结束'}} · {{day.reason}}</p>
   <div class="facts"><span>净资产<b>{{cash(book.nav)}}</b></span><span>累计收益<b>{{pct(book.nav/info.initial-1,true)}}</b></span><span>可用现金<b>{{cash(book.available)}}</b></span><span>待结算<b>{{cash(book.unsettled)}}</b></span><span>应收股息<b>{{cash(book.receivable)}}</b></span><span>仓位<b>{{pct(book.exposure)}}</b></span><span>回撤<b>{{pct(book.drawdown)}}</b></span><span>当日交易成本<b>{{cash(book.fees)}}</b></span></div>
   <figure v-if="chart" style="margin:0">
    <figcaption class="wf-tools"><b>净资产走势 · {{marketInfo.currency}}</b><span class="wf-muted">区间 {{cash(chart.low)}} 至 {{cash(chart.high)}} · 虚线为期初 {{cash(info.initial)}}</span></figcaption>
    <svg class="wf-chart" viewBox="0 0 1000 144" role="img" :aria-label="'截至 '+chart.last+' 净资产 '+cash(book.nav)" preserveAspectRatio="none">
     <line x1="0" x2="1000" :y1="chart.base" :y2="chart.base" stroke="#9ab6d2" stroke-dasharray="6 5"/>
     <circle v-if="chart.single" cx="5" :cy="chart.firstY" r="5" fill="#6ee0d2"/>
    <path :d="chart.path" stroke="#6ee0d2" stroke-width="2.5" fill="none" vector-effect="non-scaling-stroke"/>
    </svg>
    <div class="wf-tools wf-muted"><span>{{chart.first}}</span><span>{{chart.last}}</span></div>
   </figure>
   <p>风险触发与调仓 · {{book.brake||book.rebalance.join('、')||'维持现有预算'}} · 待执行 {{book.orders}} 笔 · 保护指令 {{book.guards}} 笔 · 预估年化波动 {{pct(book.risk?.volatility)}} · β {{book.risk?.beta.toFixed(2)??'—'}}</p>
   <div class="scroll" tabindex="0"><table><thead><tr><th>股票</th><th>持仓</th><th>目标股数</th><th>净委托</th><th>仓位</th><th>目标仓位</th><th>风险贡献</th><th>预计成本</th><th>预计净增益</th><th>动作</th><th>原因</th></tr></thead>
    <tbody><tr v-for="r in book.rows" :key="r.symbol"><td>{{r.symbol}}</td><td>{{r.held}}</td><td>{{r.target}}</td><td>{{r.quantity}}</td><td class="af-number">{{pct(r.current_weight)}}</td><td class="af-number">{{pct(r.target_weight)}}</td><td class="af-number">{{pct(r.risk_share)}}</td><td>{{cash(r.estimated_cost)}}</td><td>{{cash(r.expected_gain)}}</td><td>{{r.action}}</td><td>{{r.reason}}</td></tr></tbody>
   </table></div>
   <h3>子策略预算与独立表现</h3>
   <p>各子策略独立核算收益，只有合并后的净委托占用组合资金。切换到单一规则后，子策略仅供对照。</p>
   <div class="scroll" tabindex="0"><table><thead><tr><th>子策略</th><th>参考预算</th><th>独立日收益</th><th>独立仓位</th><th>交易成本</th><th>各股票目标股数</th></tr></thead>
    <tbody><tr v-for="(s,k) in day.sleeves" :key="k"><td>{{context.names[k]||k}}</td><td class="af-number">{{pct(day.budgets[k]/10000)}}</td><td class="af-number">{{pct(s.daily_return,true)}}</td><td class="af-number">{{pct(s.exposure)}}</td><td>{{cash(s.fees)}}</td><td>{{book.rows.filter(r=>r.intents?.[k]).map(r=>r.symbol+' '+r.intents?.[k]?.target).join(' · ')||'仅对照'}}</td></tr></tbody>
   </table></div>
   <h3>成交与拒绝</h3>
   <p v-if="!book.fills.length">当日无成交或拒单。</p>
   <div v-else class="scroll" tabindex="0"><table><thead><tr><th>决策日</th><th>股票</th><th>状态</th><th>成交股数</th><th>成交价</th><th>费用</th><th>冲击成本</th><th>已实现损益</th><th>原因</th></tr></thead>
    <tbody><tr v-for="(f,i) in book.fills" :key="i"><td>{{f.decision}}</td><td>{{f.symbol}}</td><td>{{labels[f.status]||f.status}}</td><td>{{f.quantity??0}}</td><td>{{cash(f.price_cents)}}</td><td>{{cash(f.fee_cents)}}</td><td>{{cash(f.impact_cents)}}</td><td>{{cash(f.pnl)}}</td><td>{{f.reason}}</td></tr></tbody>
   </table></div>
   <h3>滚动复评</h3>
   <p v-if="day.base&&day.candidate">同期对照净值 {{cash(day.base.nav)}} · 候选净值 {{cash(day.candidate.nav)}}</p>
   <div class="scroll" tabindex="0"><table><thead><tr><th>交易日窗口</th><th>净收益</th><th>超额收益</th><th>最大回撤</th><th>夏普比率</th><th>平均仓位</th><th>卖出笔数</th><th>胜率</th><th>交易成本</th></tr></thead>
    <tbody><tr v-for="n in context.rules.windows" :key="n"><td>{{n}} 日</td><template v-if="day.windows[n]"><td class="af-number">{{pct(day.windows[n].net,true)}}</td><td class="af-number">{{pct(day.windows[n].excess,true)}}</td><td class="af-number">{{pct(day.windows[n].drawdown)}}</td><td>{{day.windows[n].sharpe?.toFixed(2)??'—'}}</td><td class="af-number">{{pct(day.windows[n].exposure)}}</td><td>{{day.windows[n].sells}}</td><td class="af-number">{{pct(day.windows[n].win_rate)}}</td><td>{{cash(day.windows[n].cost)}}</td></template><td v-else colspan="8">当前版本样本不足</td></tr></tbody>
   </table></div>
   <small :title="info.head">日结证据链已核对 · {{short(info.head)}}</small>
  </section>
 </template>
</div>
</template>
