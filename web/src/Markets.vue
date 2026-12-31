<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import MarketArt from './MarketArt.vue'
import DubheBrand from './DubheBrand.vue'
import Icon from './Icon.vue'
import {groups} from './research'
import {centerLabel} from './centers'
type Market={name:string,code:string,zone:string,currency:string,trading:string,latest:string,exchanges:string[],assets:string[]}
type Profile={legacy?:boolean,markets:Market[],last:string,admin:boolean,reserved:Record<string,string>}
type User={name:string,enabled:number,markets:string,quota:number}
const props=defineProps<{token:string,username:string,panel:string}>()
const emit=defineEmits<{logout:[],expired:[],open:[code:string,token:string]}>()
const profile=ref<Profile>(), market=ref<Market>(), summary=ref<any>(), settings=ref<any>()
const error=ref(''),message=ref(''),busy=ref(false),tab=ref(0),symbol=ref(''),windowSize=ref(5)
const day=ref(''),lots=ref(1),now=ref(new Date()),source=ref(''),exchange=ref(''),asset=ref(''),code=ref(''),lot=ref(1),csv=ref('')
const codes=['CN','HK','US']
const marketOrder=new Map(codes.map((code,index)=>[code,index]))
const user=ref({name:'',password:'',quota:2,markets:[...codes],enabled:true}),editing=ref(false)
const permission=ref({name:'@owner',role:'viewer',password:''})
const roleLabels={viewer:'只读',validator:'独立验证员',risk:'独立风控',trader:'模拟交易员'}
function setPermission(disable=false){
 const {name,role,password}=permission.value
 if(disable&&!confirm('确认停用 '+name+':'+role+' 并注销其会话？'))return
 admin('roles',{name,role,password:disable?undefined:password})
 permission.value.password=''
}
const controller=new AbortController()
let generation=0
const choices=computed(()=>[...(profile.value?.markets??[])].sort((a,b)=>
 (marketOrder.get(a.code)??codes.length)-(marketOrder.get(b.code)??codes.length)
))
const cap=ref(100),paused=ref(false),goal=ref('')
const book=computed(()=>summary.value?.portfolio)
const names:Record<string,string>={legacy:'历史实验',train:'模型训练',auto:'自主研究',paper:'模拟回放',active:'排队或运行中',paused:'暂停',done:'完成',failed:'失败'}
const fmt=(v:number)=> (v/10000).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:4})
const pct=(v:number)=>(v*100).toFixed(2)+'%'
async function api(path='',data?:unknown){
 const res=await fetch('/api/v1/spaces'+path,{method:data?'POST':'GET',cache:'no-store',signal:controller.signal,
 headers:{Authorization:'Bearer '+props.token,'Content-Type':'application/json'},body:data?JSON.stringify(data):undefined})
 if(res.status===401){emit('expired');throw Error('请重新登录')}
 const json=await res.json()
 if(!res.ok)throw Error(typeof json.detail==='string'?json.detail:'请检查输入格式和取值范围')
 return json
}
async function run(f:()=>Promise<void>){
 if(busy.value)return
 busy.value=true;error.value=message.value=''
 try{await f()}catch(e){error.value=(e as Error).message}finally{busy.value=false}
}
async function home(){
 ++generation; market.value=summary.value=settings.value=undefined;tab.value=0
 profile.value=await api()
 document.title='选择交易市场 · 恒丰量化'
}
async function refresh(){
 const id=++generation
 const m=market.value?.code
 if(!m)return
 const data=await api('/'+m+'/summary?symbol='+encodeURIComponent(symbol.value))
 if(id!==generation || m!==market.value?.code || data.market!==m)return
 if(!summary.value){
  cap.value=data.portfolio.cap??100;paused.value=data.portfolio.paused??false;goal.value=data.portfolio.goal??''
 }
 summary.value=data
 if(!symbol.value && data.quotes.length){symbol.value=data.quotes[0].symbol;await refresh()}
}
function enter(m:Market,tools=false){
 void run(async()=>{
  if(profile.value?.legacy && m.code==='US'){emit('open',m.code,'');return}
  if(!tools){
   const result=await api('/'+m.code+'/enter',{})
   if(result.market!==m.code||!result.token?.startsWith('room.'))throw Error('未能验证市场会话')
   emit('open',m.code,result.token)
   return
  }
  ++generation;summary.value=settings.value=undefined;market.value=m;tab.value=0
  symbol.value=day.value=code.value=csv.value=source.value='';lots.value=1;windowSize.value=5
  exchange.value=m.exchanges[0];asset.value=m.assets[0];lot.value=m.code==='CN'?100:1
  document.title=m.name+' · 恒丰量化'
  await refresh()
 })
}
function act(path:string,data:any){
 void run(async()=>{const result=await api('/'+market.value?.code+'/'+path,data)
 message.value=path==='bars'?'新增 '+result.inserted+' 条日线':'已保存'
 await refresh()})
}
function task(kind:string,action='start',s=symbol.value){act('tasks',{kind,action,symbol:s,lookback:windowSize.value})}
function upload(){
 const bars=csv.value.trim().split(/\r?\n/).map(line=>{const [day,close]=line.trim().split(',');return {day,close}})
 act('bars',{symbol:code.value,exchange:exchange.value,asset:asset.value,source:source.value,lot:lot.value,bars})
}
function edit(u?:User){
 editing.value=!!u
 user.value=u?{name:u.name,password:'',quota:u.quota,markets:u.markets.split(','),enabled:!!u.enabled}
 :{name:'',password:'',quota:2,markets:[...codes],enabled:true}
}
function admin(path='',data?:unknown){
 void run(async()=>{
 if(path){await api('/admin/'+path,data);edit();profile.value=await api();message.value='设置已保存'}
 settings.value=await api('/admin')
 })
}
function save(){admin('users',{...user.value,password:user.value.password||undefined})}
const clock=setInterval(()=>{now.value=new Date()},1000)
const poll=setInterval(()=>{
 if(!busy.value&&!document.hidden){
 if(market.value && !settings.value)void refresh().catch(e=>{error.value=e.message})
 else if(!settings.value)void api().then(v=>profile.value=v).catch(e=>error.value=e.message)
 }
},15000)
onMounted(async()=>{
 await run(home)
 const choice=choices.value.find(m=>m.code===props.panel)
 if(choice)enter(choice,true)
})
onBeforeUnmount(()=>{controller.abort();clearInterval(clock);clearInterval(poll)})
</script>
<template>
<div class="markets" :class="{picker:!market && !settings}">
<header>
 <DubheBrand/>
 <button v-if="market" @click="run(home)">{{market.name}} ▾</button>
 <nav v-if="market && !settings">
  <button v-for="(g,i) in groups" :key="g.icon" :class="{active:i===tab}" @click="tab=i"><Icon :name="g.icon"/>{{centerLabel(g)}}</button>
 </nav>
 <span class="account">{{username}} <span>模拟环境</span></span>
 <button v-if="profile?.admin && !settings" @click="admin()"><Icon name="settings"/>系统管理</button>
 <button @click="emit('logout')"><Icon name="logout"/>退出登录</button>
</header>
<main>
 <p v-if="error" role="alert">{{error}} <button @click="run(home)">返回市场选择</button></p>
 <p v-if="message" role="status">{{message}}</p>
 <template v-if="settings">
 <h1>系统管理</h1><button @click="run(home)">返回市场选择</button>
 <section><h2>市场开放状态</h2>
 <button v-for="m in codes" :key="m" @click="admin('markets/'+m+'?enabled='+!settings.enabled.includes(m),{})">{{m}} · {{settings.enabled.includes(m)?'已开放，点击停用':'已停用，点击开放'}}</button></section>
 <section><h2>账号与权限</h2>
 <button @click="edit()">新增账号</button>
 <button v-for="u in settings.accounts" :key="u.name" @click="edit(u)">{{u.name}} · {{u.enabled?'正常':'停用'}}</button>
 <form @submit.prevent="save">
 <label>用户名 <input v-model.trim="user.name" minlength="2" required :disabled="editing"/></label>
 <label v-if="!editing">密码 <input type="password" autocomplete="new-password" minlength="10" required v-model="user.password" placeholder="至少 10 位"/></label>
 <label v-for="c in codes" :key="c"><input type="checkbox" v-model="user.markets" :value="c"/>{{c}}</label>
 <label>任务配额 <input type="number" v-model.number="user.quota" min="1" max="6"/></label>
 <label><input type="checkbox" v-model="user.enabled"/>启用</label>
 <button class="primary" :disabled="busy || !user.markets.length">{{editing?'保存权限':'创建账号'}}</button>
 </form></section>
 <section><h2>工作空间角色</h2>
 <form @submit.prevent="setPermission()">
 <label>所属账号 <select v-model="permission.name">
  <option value="@owner">初始管理员</option>
  <option v-for="u in settings.accounts" :key="u.name" :value="u.name">{{u.name}}</option>
 </select></label>
 <label>角色 <select v-model="permission.role">
  <option v-for="(label,key) in roleLabels" :key="key" :value="key">{{label}}</option>
 </select></label>
 <label>独立密码 <input type="password" autocomplete="new-password" required minlength="10" maxlength="128" v-model="permission.password" placeholder="至少 10 位"/></label>
 <button class="primary" :disabled="busy">启用或重置密码</button>
 <button type="button" :disabled="busy" @click="setPermission(true)">停用角色</button>
 </form>
 <p>登录名　<b>{{permission.name}}:{{permission.role}}</b>　使用独立密码登录，仅可访问所属账号已开放的市场。</p>
 </section>
 <section><h2>任务监控</h2><p v-if="!settings.tasks.length">暂无任务</p>
 <p v-for="t in settings.tasks" :key="t.name+t.market+t.kind">{{t.name}} · {{t.market}} · {{names[t.kind]}} · {{names[t.state]}}</p></section>
 </template>
 <template v-else-if="!market && profile">
 <MarketArt/>
 <h1>选择交易市场</h1>
 <p>行情按市场共享。模型、回测和模拟账户仅在当前账号与市场内可用。</p>
 <h2 class="category">证券市场</h2>
 <div class="cards">
  <section v-for="m in choices" :key="m.code" :class="{recent:m.code===profile.last}">
   <MarketArt :code="m.code"/>
   <div class="line"><strong>{{m.code}} / {{m.currency}}</strong><span class="session" :class="{live:m.trading==='交易中'}">{{m.trading}}</span></div>
   <h2>{{m.name}}</h2>
   <p>{{m.assets.join(' · ')}}</p>
   <div class="fact"><Icon name="clock"/>当地时间<time>{{now.toLocaleTimeString('zh-CN',{timeZone:m.zone,hour12:false})}}</time></div>
   <div class="fact"><Icon name="calendar"/>最新共享日线<time>{{m.latest||'待接入'}}</time></div>
   <button class="enter" :disabled="busy" @click="enter(m)">进入市场 <Icon name="arrow"/><small v-if="profile.last===m.code">上次使用</small></button>
  </section>
 </div>
 <p v-if="!choices.length">暂无已授权市场</p>
 <section class="future">
  <h2>后续开放</h2>
  <div class="future-scroll" tabindex="0">
   <div v-for="(value,key) in profile.reserved" :key="key" class="future-row">
    <b><Icon :name="({'证券市场':'chart','期货市场':'layers','外汇市场':'refresh','数字资产市场':'data'} as Record<string,string>)[key] || 'grid'"/>{{key}}</b>
    <span v-for="item in value.split(' · ')" :key="item">{{item}}</span>
   </div>
  </div>
 </section>
 </template>
 <template v-else-if="market && summary">
 <div class="line"><h1>{{centerLabel(groups[tab])}}</h1>
 <button @click="enter(market)">返回工作台 →</button></div>
 <div class="cards" v-if="tab===0||tab===4">
 <section><span>账户净值 · {{market.currency}}</span><h2>{{fmt(book.equity)}}</h2>收益 {{pct(book.equity/1e9-1)}}</section>
 <section><span>可用资金</span><h2>{{fmt(book.cash)}}</h2>结算日 {{book.day||'尚未回放'}}</section>
 <section><span>共享证券</span><h2>{{summary.quotes.length}}</h2>自选 {{summary.watch.length}} · 任务 {{summary.tasks.length}}</section>
 </div>
 <section>
 <div class="line"><h2>{{market.name}} · {{market.currency}}</h2><button @click="run(refresh)">刷新</button></div>
 <p v-if="!summary.quotes.length">暂无已核验的日线，训练与模拟回放暂不可用。请由管理员在数据管理中心导入。</p>
 <template v-else>
 <label>证券 <select v-model="symbol" :disabled="busy" @change="day='';summary.bars=[];run(refresh)"><option v-for="q in summary.quotes" :key="q.symbol" :value="q.symbol">{{q.symbol}} · {{q.bars}} 日 · {{q.day}}</option></select></label>
 <button @click="task('watch')">{{summary.watch.includes(symbol)?'移出自选':'加入自选'}}</button>
 <button v-for="s in summary.watch" :key="s" @click="symbol=s;day='';run(refresh)">{{s}}</button>
 <p v-if="summary.bars.length">最新收盘 {{fmt(summary.bars.at(-1).price)}} · 每手 {{summary.bars.at(-1).lot}} · 来源 {{summary.bars.at(-1).source}}</p>
 </template></section>
 <section v-if="tab===1"><h2>自动日线采集 · 腾讯行情</h2>
 <p>所有账号共用当前市场的采集结果。仅接收已收盘日线，已有价格冲突时保留原记录。</p>
 <article v-for="f in summary.feeds" :key="f.symbol">
 <strong>{{f.exchange}} · {{f.symbol}} · {{f.asset}}</strong>　{{f.enabled?f.note:'已停用'}}
 <button v-if="profile?.admin" @click="act('feed',{symbol:f.symbol,exchange:f.exchange,asset:f.asset,lot:f.lot,enabled:!f.enabled})">{{f.enabled?'停用':'启用'}}</button></article>
 </section>
 <section v-if="tab===1 && profile?.admin"><h2>添加采集证券或导入公共收盘价</h2>
 <form @submit.prevent="upload">
 <select v-model="exchange" aria-label="交易所"><option v-for="x in market.exchanges" :key="x">{{x}}</option></select>
 <select v-model="asset" aria-label="品种"><option v-for="x in market.assets" :key="x">{{x}}</option></select>
 <input v-model.trim="code" placeholder="证券代码" required/><input v-model.trim="source" placeholder="数据来源" required/>
 <label>每手数量 <input type="number" min="1" required v-model.number="lot"/></label>
 <button type="button" :disabled="!code||busy" @click="act('feed',{symbol:code,exchange,asset,lot,enabled:true})">加入自动采集</button>
 <textarea required v-model="csv" placeholder="每行 日期,收盘价（无表头）&#10;YYYY-MM-DD,价格"></textarea><button class="primary">校验并保存</button>
 </form></section>
 <section v-if="[2,3,5].includes(tab)"><h2>动量因子 · 岭回归</h2>
 <p>以过去 N 日涨幅预测下一交易日收益。滚动回测延迟一根日线执行，单边模拟费率 0.1%。自主研究在新日线到达后比较多个窗口，保留平均绝对误差最低的版本。</p>
 <label>窗口 N <input type="number" min="1" max="120" v-model.number="windowSize"/></label>
 <button class="primary" :disabled="!symbol||busy" @click="task('train')">训练并回测</button>
 <button :disabled="!symbol||busy" @click="task('auto')">启动自主研究</button></section>
 <section v-if="tab===3||tab===4"><h2>投资目标与模拟风控</h2>
 <form @submit.prevent="act('policy',{cap,paused,goal})">
 <label>投资目标 <input v-model="goal" maxlength="120"/></label>
 <label>单证券上限 % <input type="number" min="1" max="100" required v-model.number="cap"/></label>
 <label><input type="checkbox" v-model="paused"/>暂停模拟回放</label><button>保存当前市场设置</button>
 </form></section>
 <section v-if="tab===4"><h2>历史模拟交易</h2><p>下一交易日收盘成交，模拟费率 0.1%，不发送外部委托。每次结算推进整个账户日期。</p>
 <form @submit.prevent><label>决策日 <select v-model="day"><option v-for="b in summary.bars.slice(0,-1)" :key="b.day" :disabled="b.day<book.day">{{b.day}}</option></select></label>
 <label>手数 <input type="number" min="1" v-model.number="lots"/></label>
 <button v-for="side in ['buy','sell']" :key="side" :disabled="!day||busy" @click="act('replay',{symbol,side,day,lots})">{{side==='buy'?'模拟买入':'模拟卖出'}}</button></form>
 <h2>下一交易日模拟委托</h2><p>沿用上方手数，当前账户同一时间可挂一笔。收到下一根日线后按收盘价撮合并检查风控。</p>
 <button v-for="side in ['buy','sell']" :key="side" :disabled="!summary.bars.length||busy||book.paused" @click="act('orders',{symbol,side,day:summary.bars.at(-1).day,lots})">{{side==='buy'?'挂单买入':'挂单卖出'}} {{lots}} 手</button>
 <p v-for="o in summary.orders" :key="o.id">{{o.day}} · {{o.symbol}} · {{o.note}} <button v-if="o.state==='pending'" @click="act('orders/'+o.id+'/cancel',{})">撤单</button></p>
 <p v-for="(qty,s) in book.positions" :key="s">{{s}} · 持仓 {{qty}}</p></section>
 <section v-if="tab!==1"><h2>工作空间任务</h2><p v-if="!summary.tasks.length">尚未启动任务</p>
 <p v-for="t in summary.tasks" :key="t.kind">{{names[t.kind]}} · {{t.symbol}} · {{names[t.state]}} {{t.note}}
 <button v-if="['active','paused'].includes(t.state)" @click="task(t.kind,t.state==='active'?'pause':'resume',t.symbol)">{{t.state==='active'?'暂停':'恢复'}}</button></p></section>
 <section v-if="tab!==1"><h2>最近记录</h2><p v-if="!summary.records.length">暂无记录</p>
 <article v-for="r in summary.records" :key="r.id">
 <strong>{{r.symbol}} · {{names[r.kind]}} · {{r.id.slice(0,8)}}</strong>
 <p v-if="r.generation && r.kind==='auto'">第 {{r.generation}} 代 · {{r.candidates.length}} 个候选 · 上代 {{r.parent?.slice(0,8)||'无'}}</p>
 <p v-if="r.model">{{r.model.day}} · 窗口 {{r.model.lookback}} · 预测 {{pct(r.model.forecast)}} · 平均绝对误差 {{pct(r.model.mae)}} · 回测收益 {{pct(r.model.gain)}} · 验证 {{r.model.validation}} 日</p>
 <p v-else-if="r.kind==='legacy'">原工作台运行 {{r.run}} · 已核验快照 {{r.snapshot}}</p>
 <p v-else>{{r.day}} → {{r.fill}} · {{r.side==='buy'?'买入':'卖出'}} {{r.shares}} × {{fmt(r.price)}} · 费用 {{fmt(r.fee)}}</p>
 </article></section>
 </template>
 <p v-else-if="busy">正在载入工作空间…</p>
</main>
</div>
</template>
<style scoped>
.markets{background:#00132d;color:#eff6ff;height:100dvh;overflow:auto;font:15px/1.6 Inter,"Microsoft YaHei",sans-serif}
header,nav,form,.line,button,label{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header{padding:12px 2vw;background:#00132c;border-bottom:1px solid #245184}
.account{margin-left:auto}.line{justify-content:space-between}
main{width:min(1220px,94%);margin:3vh auto;padding-bottom:40px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(290px,100%),1fr));gap:14px}
section{background:#032047;border:1px solid #245184;border-radius:6px;padding:18px;margin:10px 0;min-width:0;overflow-wrap:anywhere}
section.recent{border-color:#65aeff}
h1,h2{color:#f5f9ff;font-weight:600;margin:14px 0}h1{font-size:28px}h2{font-size:20px}
p,span{color:#a2bfdf}strong{color:#85c4ff}p[role=alert]{color:#ffb598}
button,select,input,textarea{color:#eff6ff;background:#041d40;border:1px solid #245184;border-radius:6px;min-height:36px;padding:5px 10px;max-width:100%;font:inherit}
button,label{display:inline-flex;justify-content:center;gap:8px;margin:4px;cursor:pointer}
button:hover,button.active,button.primary{background:#0965d8}button:disabled{opacity:.55;cursor:default}
:focus-visible{outline:2px solid #65aeff}input[type=number]{width:100px}textarea{width:100%;min-height:120px}
article{padding:12px 0;border-top:1px solid #245184}nav{gap:0}form{margin-top:14px}
@media(max-width:700px){nav{flex-wrap:nowrap;max-width:100%;overflow:auto}button{white-space:nowrap;min-height:44px}.account{margin:0}label{max-width:100%}}
</style>

<style scoped src="./market-picker.css"></style>
