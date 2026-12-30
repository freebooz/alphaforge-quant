<script setup lang="ts">
import {computed,onMounted,ref} from 'vue'
import Drawer from './Drawer.vue'
import {type Api,when} from './research'
import {onKpi} from './workspaceActivity'

const props=defineProps<{api:Api;role:string}>()
const fields={day:'每日预算 · USD',month:'每月预算 · USD',single:'单次上限 · USD',input_rate:'输入单价',cached_rate:'缓存输入单价',output_rate:'输出单价',max_input:'输入上限 · Token',max_output:'输出上限 · Token',daily_calls:'每日请求上限',daily_tokens:'每日 Token 上限',concurrency:'最大并发',interval:'同证券间隔 · 秒'}
type Settings=Record<keyof typeof fields,number>&{model:string;automatic:boolean;grants:string[];retention:boolean;events:boolean;priority:number;prompt:string}
type Service={provider:string;evaluation:{samples:number;accepted:number;reviewed:number;cost:number;reason:string};endpoint:string;credential:boolean;revision:number;configured:boolean;enabled:boolean;checked:string;models:string[];health:string;settings:Settings;usage:{day:number;month:number;held:number;requests:number;tokens:number;active:number}}
type Log={id:string;started:string;provider:string;model:string;purpose:string;state:string;elapsed_ms:number|null;cost:number|null;tokens:number|null}
type Finding=Log&{result:string;prompt:string;evidence:string;verdict:string}
type Overview={services:Service[];master:boolean;centers:Record<string,string>;prompts:Record<string,string>;day:string;success:number|null;p95:number|null;events:{enabled:boolean;model:string;reason:string;sources:string[];day_limit_usd:number;month_limit_usd:number};records:Log[];findings:Finding[];audit:{id:string;stamp:string;actor:string;provider:string;action:string;revision:number}[];trend:{day:string;n:number;cost:number|null}[]}
const data=ref<Overview>(),edit=ref<Service>(),secret=ref(''),busy=ref(false),error=ref(''),message=ref('')
const manager=computed(()=>['dev','research'].includes(props.role))
const tabs=['服务总览','业务诊断','调用监控','效果评审','操作审计']
const tab=ref(0),purpose=ref('training'),picked=ref('')
const states:Record<string,string>={NEW:'未配置',DELETED:'未配置',DRAFT:'草稿',CONNECTED:'连接正常',VERIFIED:'推理通过',NO_MODEL:'模型不可用',EMPTY:'无可用模型',INVALID_RESPONSE:'响应校验失败',NETWORK:'网络不可达',HTTP_401:'密钥无效',HTTP_403:'权限不足',HTTP_429:'请求受限',TIMEOUT:'响应超时',RESERVED:'已预占',COMPLETED:'已完成',SAVED:'已保存',INSUFFICIENT:'证据不足',OVER_LIMIT:'用量超限'}
const label=(s:string)=>states[s]||s
const money=(n:number|null)=>n==null?'待核账':'$'+(n/1e6).toLocaleString('en-US',{maximumFractionDigits:6})
const pct=(n:number|null)=>n==null?'—':(100*n).toFixed(2)+'%'
const ratio=(s:Service)=>{
 const legacy=s.provider==='OpenAI'&&!s.revision?data.value?.events:undefined
 const day=legacy?.day_limit_usd||s.settings.day,month=legacy?.month_limit_usd||s.settings.month
 return day&&month?Math.max(s.usage.day/day,s.usage.month/month)/1e6:null
}
const usable=(s:Service)=>s.enabled&&s.health==='VERIFIED'
const choices=computed(()=>data.value?.services.filter(s=>usable(s)&&s.settings.grants.includes(purpose.value)).sort((a,b)=>a.settings.priority-b.settings.priority)||[])
const target=computed(()=>picked.value?choices.value.find(s=>s.provider===picked.value):choices.value[0])
const cards=computed(()=>{
 const d=data.value!
 const active=d.services.filter(usable),configured=d.services.filter(s=>s.configured)
 const sum=(key:keyof Service['usage'])=>d.services.reduce((n,s)=>n+s.usage[key],0)
 const ratios=d.services.map(ratio).filter((n):n is number=>n!==null)
 const max=ratios.length?Math.max(...ratios):null
 const tone=(n:number|null,y:number,r:number)=>n==null?'':n>=r?'bad':n>=y?'warn':'ok'
 return [
 ['已验证启用',active.length+' / '+configured.length,active.length?'ok':'',0],
 ['可用模型',active.length,'',0],['今日调用',sum('requests'),'',2],
 ['成功率',pct(d.success),d.success==null?'':d.success<.95?'bad':d.success<.99?'warn':'ok',2],
 ['P95 延迟',d.p95==null?'—':d.p95+' ms',tone(d.p95,3001,10001),2],
 ['今日 Token',sum('tokens').toLocaleString(),'',2],['今日费用含预占',money(sum('day')),'',2],
 ['最高预算使用率',pct(max),tone(max,.7,.9),2]
 ] as const
})
let sequence=0
async function refresh(){
 const id=++sequence
 try{const d=await props.api<Overview>('ai');if(id===sequence)data.value=d}
 catch(e){if(id===sequence)error.value=(e as Error).message}
}
onMounted(refresh)
onKpi(['ai'],refresh)
function close(){secret.value='';edit.value=undefined}
function open(s:Service){error.value=message.value=secret.value='';edit.value=JSON.parse(JSON.stringify(s))}
async function act(action:string,s?:Service,extra:Record<string,unknown>={}){
 if(busy.value)return
 const caution:Record<string,string>={
  enable:'启用已勾选的授权。自动诊断或事件分析可能在后台产生费用。',
  delete:'清除服务和凭据并停用后续请求？已有账单及审计记录保留。',
  probe:'向 '+s?.provider+' 发送合成样例进行推理测试，可能产生费用并计入预算。',
  diagnose:'向 '+s?.provider+' 发送当前中心标识、运行数、等待数及失败标记，可能产生费用。'
 }
 if(caution[action]&&!window.confirm(caution[action]))return
 busy.value=true;error.value=message.value=''
 try{
  const out=await props.api<{state:string;ms?:number;cost?:number|null;tokens?:number}>('ai/'+action,{method:'POST',
   body:JSON.stringify({provider:s?.provider,revision:s?.revision,confirm:!!caution[action],...extra})})
  message.value=(s?s.provider+' · ':'')+label(out.state)+(out.ms!=null?' · '+out.ms+' ms · '+(out.tokens??'—')+' Token · '+money(out.cost??null):'')
  if(action==='save'){close();message.value+=' · 已暂停，请检查连接并完成推理测试'}
  if(action==='diagnose'&&out.state==='COMPLETED')tab.value=3
 }catch(e){error.value=(e as Error).message}
 finally{secret.value='';await refresh();busy.value=false}
}
function save(){
 const s=edit.value!
 if(!s.settings.grants.includes('training'))s.settings.events=false
 if(s.provider==='OpenAI'&&!s.revision&&data.value?.events.enabled&&!confirm('保存后将接管并暂停原环境变量事件服务，是否继续？'))return
 void act('save',s,{settings:s.settings,key:secret.value||undefined})
}
function summary(f:Finding){
 const e=JSON.parse(f.evidence)
 return '运行 '+e.running+' · 等待 '+e.waiting+' · 失败标记 '+(e.failed?'是':'否')
}
</script>

<template>
<section class="card ai-center" aria-label="AI 服务管理">
 <div class="ai-row"><h2>AI 服务管理</h2><span>{{data?.day}} UTC · 仅限研究</span><button class="plain" :disabled="busy" @click="error='';refresh()">刷新</button></div>
 <p v-if="error&&!edit" role="alert" class="bad">{{error}}</p>
 <p v-if="message" role="status">{{message}}</p>
 <template v-if="data">
 <div class="ai-cards"><button v-for="[name,value,color,id] in cards" :key="name" :class="color" @click="tab=id"><span>{{name}}</span><strong>{{value}}</strong></button></div>
 <nav class="ai-row" aria-label="AI 管理视图"><button v-for="(name,i) in tabs" :key="name" :aria-pressed="tab===i" class="plain" @click="tab=i">{{name}}</button></nav>
 <template v-if="tab===0">
 <p v-if="!manager">当前身份仅可查看配置及用量。</p>
 <p v-if="!data.master" class="warn">加密主密钥尚未初始化，云服务凭据不可保存。</p>
 <p>先设置密钥，再获取模型、选择模型并保存预算。通过推理测试后可启用。修改配置将暂停服务。</p>
 <div class="scroll"><table aria-label="AI 服务列表">
 <thead><tr><th>服务商</th><th>模型</th><th>状态</th><th>上次检测</th><th>今日调用</th><th>本月含预占</th><th>预算使用</th><th>操作</th></tr></thead>
 <tbody><tr v-for="s in data.services" :key="s.provider">
 <th>{{s.provider}}</th><td>{{s.settings.model||'—'}}</td>
 <td :class="usable(s)?'ok':s.enabled?'warn':''">{{s.enabled?'已启用':s.configured?'已暂停':'未启用'}} · {{label(s.health)}}</td>
 <td>{{s.checked?when(s.checked):'—'}}</td><td>{{s.usage.requests}}</td><td>{{money(s.usage.month)}}</td><td>{{pct(ratio(s))}}</td>
 <td><div class="ai-actions">
 <template v-if="manager">
 <button class="link" :disabled="busy" @click="open(s)">{{s.configured?'设置':'添加服务'}}</button>
 <button v-if="s.configured" class="link" :disabled="busy" @click="act('connect',s)">获取模型</button>
 <button v-if="s.settings.model" class="link" :disabled="busy" @click="act('probe',s)">推理测试</button>
 <button v-if="!s.enabled&&s.health==='VERIFIED'" class="link" :disabled="busy" @click="act('enable',s)">启用</button>
 </template>
 <button v-if="s.enabled&&(manager||role==='risk')" class="link" :disabled="busy" @click="act('pause',s)">暂停</button>
 <button v-if="manager&&s.configured" class="link bad" :disabled="busy" @click="act('delete',s)">删除</button>
 </div></td></tr></tbody></table></div>
 <p>OpenAI 后台事件分析 · {{data.events.enabled?'已配置':'未启用'}} · {{data.events.reason}} · 可用来源 {{data.events.sources.join('、')||'无'}}。{{!data.services[0].revision?'当前沿用环境变量，控制面板不读取原密钥。':''}}</p>
 <p>可用模型统计已启用且最近推理测试通过的默认模型。预算按各服务日、月两项中的较高比例计算，费用依据配置费率估算。</p>
 </template>
 <template v-if="tab===1">
 <h3>运行诊断</h3>
 <div class="ai-row"><select aria-label="业务中心" v-model="purpose" @change="picked=''"><option v-for="(name,key) in data.centers" :key="key" :value="key">{{name}}</option></select>
 <select aria-label="模型路由" v-model="picked"><option value="">自动选择 · 按优先级</option><option v-for="s in choices" :key="s.provider">{{s.provider}}</option></select>
 <button v-if="manager" :disabled="!target||busy" @click="act('diagnose',target,{purpose})">运行诊断</button></div>
 <p>{{target?target.provider+' / '+target.settings.model+' · '+target.settings.prompt:'当前中心暂无已授权且测试通过的服务。'}}</p>
 <p>只发送中心标识、运行数、等待数和失败标记。建议供研究员评审，不执行交易或修改风控。请求失败不会自动转发给其他服务商。</p>
 </template>
 <template v-if="tab===2">
 <p>最近七个有调用的 UTC 日期 · 柱长表示请求量，费用仅含已结算记录。</p>
 <div class="ai-row" v-for="v in data.trend" :key="v.day"><span>{{v.day}}</span><meter :max="Math.max(...data.trend.map(t=>t.n))" :value="v.n"/>{{v.n}} 次 · {{money(v.cost)}}</div>
 <p v-if="!data.records.length">暂无调用。连接检查不会计入推理请求。</p>
 <div v-else class="scroll"><table aria-label="AI 调用记录"><thead><tr><th>时间</th><th>服务商</th><th>模型</th><th>用途</th><th>状态</th><th>延迟</th><th>Token</th><th>费用</th></tr></thead>
 <tbody><tr v-for="v in data.records" :key="v.id"><td>{{when(v.started)}}</td><td>{{v.provider}}</td><td>{{v.model}}</td><td>{{data.centers[v.purpose]||(v.purpose==='probe'?'推理测试':'事件分析')}}</td><td>{{label(v.state)}}</td><td>{{v.elapsed_ms??'—'}} ms</td><td>{{v.tokens??'—'}}</td><td>{{money(v.cost)}}</td></tr></tbody></table></div>
 </template>
 <template v-if="tab===3">
 <p>评审只记录研究建议的采纳情况。外部事件的独立对照结果见 <a class="link" href="#/model-center">模型研发中心</a>。</p>
 <div class="scroll"><table aria-label="诊断效果评估"><thead><tr><th>服务商</th><th>模型</th><th>提示词</th><th>最近诊断</th><th>采纳 / 已评</th><th>已结费用</th><th>自动诊断</th></tr></thead>
 <tbody><tr v-for="s in data.services.filter(v=>v.configured)" :key="s.provider"><th>{{s.provider}}</th><td>{{s.settings.model||'—'}}</td><td>{{s.settings.prompt}}</td><td>{{s.evaluation.samples}}</td><td>{{s.evaluation.accepted}} / {{s.evaluation.reviewed}}</td><td>{{money(s.evaluation.cost)}}</td><td>{{s.evaluation.reason||(usable(s)&&s.settings.automatic?'已授权':'未启用')}}</td></tr></tbody></table></div>
 <p>按当前模型和提示词统计最近 50 次诊断。连续 5 项驳回暂停自动诊断，15 分钟内连续 3 次调用失败则临时冷却。</p>
 <p v-if="!data.findings.length">暂无业务诊断结果。</p>
 <article v-for="f in data.findings" :key="f.id">
 <h3>{{data.centers[f.purpose]}} · {{f.provider}} / {{f.model}} · {{f.prompt}}</h3>
 <p>{{when(f.started)}} · {{summary(f)}}</p>
 <p>发现　{{JSON.parse(f.result).finding}}</p><p>假设　{{JSON.parse(f.result).hypothesis}}</p><p>验证　{{JSON.parse(f.result).verification}}</p>
 <span v-if="f.verdict">{{f.verdict==='accept'?'已采纳':'已驳回'}}</span>
 <div class="ai-row" v-else-if="manager||role==='validator'"><button v-for="v in ['accept','reject']" :key="v" :disabled="busy" @click="act('review',undefined,{request_id:f.id,verdict:v})">{{v==='accept'?'采纳':'驳回'}}</button></div>
 </article>
 </template>
 <template v-if="tab===4">
 <p v-if="!data.audit.length">暂无配置操作。</p>
 <div v-else class="scroll"><table aria-label="AI 操作记录"><thead><tr><th>时间</th><th>服务商</th><th>操作身份</th><th>操作</th><th>版本</th></tr></thead>
 <tbody><tr v-for="v in data.audit" :key="v.id"><td>{{when(v.stamp)}}</td><td>{{v.provider}}</td><td>{{v.actor}}</td><td>{{v.action}}</td><td>{{v.revision}}</td></tr></tbody></table></div>
 </template>
 <Drawer v-if="edit" :title="edit.provider+' · 服务设置'" wide @close="close">
 <form class="ai-form" @submit.prevent="save">
 <h3>连接配置</h3><p>{{edit.endpoint}} · 固定地址</p>
 <label v-if="edit.provider!=='Ollama'">API Key {{edit.credential?'· 已加密保存，留空保留现有密钥':''}}
 <input type="password" autocomplete="new-password" v-model.trim="secret" maxlength="512" placeholder="输入或替换密钥"></label>
 <p v-else>仅使用 Docker 宿主机的 Ollama 服务。请先确保该服务可达，并禁用云模型。</p>
 <div class="ai-fields">
 <label>默认模型<select v-model="edit.settings.model"><option value="">保存后在列表中获取模型</option><option v-for="m in edit.models" :key="m">{{m}}</option></select></label>
 <label>优先级 · 数字小者优先<input type="number" min="1" max="999" v-model.number="edit.settings.priority" required></label>
 </div>
 <h3>模型与费用限制</h3><p>按每百万 Token 的美元单价填写。没有缓存折扣时，缓存单价填写输入单价。预算为零时禁止付费调用。</p>
 <div class="ai-fields"><template v-for="(title,key) in fields" :key="key">
 <label v-if="edit.provider!=='Ollama'||!['day','month','single','input_rate','cached_rate','output_rate'].includes(key)">{{title}}
 <input type="number" min="0" step="any" required v-model.number="edit.settings[key]"></label>
 </template></div>
 <h3>业务授权</h3><div class="ai-fields">
 <label class="ai-check" v-for="(name,key) in data.centers" :key="key"><input type="checkbox" :value="key" v-model="edit.settings.grants">{{name}}</label></div>
 <label>诊断提示词<select v-model="edit.settings.prompt"><option value="ops-v1">运行瓶颈分析 · v1</option><option value="review-v1">反向假设审查 · v1</option></select></label>
 <p>{{data.prompts[edit.settings.prompt]}}</p>
 <label class="ai-check"><input type="checkbox" v-model="edit.settings.automatic">允许后台自动诊断异常 · 可能付费</label>
 <p>仅在自主进化和目标中心均允许调度时，对失败或排队达到 3 项的已授权中心发起诊断。每个中心每天最多一次，结果只进入评审。</p>
 <label v-if="edit.provider==='OpenAI'&&edit.settings.grants.includes('training')" class="ai-check"><input type="checkbox" v-model="edit.settings.events">允许后台自动付费分析已获得外部处理许可的事件</label>
 <label class="ai-check"><input type="checkbox" v-model="edit.settings.retention">我已确认服务方的数据处理和留存条件，允许发送合成样例及勾选中心的运行计数</label>
 <p v-if="error" role="alert" class="bad">{{error}}</p>
 <div class="ai-row"><button type="button" class="plain" @click="close">取消</button><button :disabled="busy">保存为暂停状态</button></div>
 </form>
 </Drawer>
 </template>
</section>
</template>
<style scoped>
.ai-center,.ai-form{min-width:0;display:grid;grid-template-columns:minmax(0,1fr);gap:16px}
.ai-center{padding:clamp(12px,1.4vw,24px);margin-top:14px}
.ai-row,.ai-actions,.ai-form .ai-check{display:flex;align-items:center;gap:10px}
.ai-row{flex-wrap:wrap}.ai-row h2{margin-right:auto}
.ai-center p,.ai-form p{color:var(--dq-text-secondary);margin:0;line-height:1.7;overflow-wrap:anywhere}
.ai-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(145px,100%),1fr));gap:10px}
.ai-cards button,.ai-center article{display:grid;gap:9px;background:var(--dq-bg-card);border:1px solid var(--dq-divider);padding:14px;text-align:left;border-radius:8px}
.ai-cards button{justify-content:start;height:auto;color:var(--ink);white-space:normal;overflow-wrap:anywhere}
.ai-cards span{font-size:14px;color:var(--dq-text-secondary)}.ai-cards strong{font-size:21px;font-variant-numeric:tabular-nums}
.ai-center .ok{color:#45dabb}.ai-center .warn{color:#ffc465}.ai-center .bad,.ai-form .bad{color:#ff8893}
.ai-center button[aria-pressed=true]{background:var(--accent);color:white}
.ai-center .scroll{overflow:auto;margin:0}.ai-center :is(th,td){white-space:nowrap}
.ai-actions{flex-wrap:nowrap}.ai-center meter{width:min(50%,400px)}
.ai-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));gap:14px}
.ai-form label{display:grid;gap:6px;min-width:0}
.ai-form :is(input:not([type=checkbox]),select){width:100%;min-width:0}
.ai-form .ai-row{justify-content:flex-end}
</style>
