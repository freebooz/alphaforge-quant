<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {onKpi} from "./workspaceActivity"
import { timeNo } from "./display"
import {ref,computed,onMounted,onBeforeUnmount} from "vue"
import {type Api,pct,decimal,when} from "./research"
type Item=Record<string,any>
const props=defineProps<{api:Api,editable:boolean,controlPanel?:boolean}>()
import CnFactorLibrary from "./CnFactorLibrary.vue"
const tabs=["因子总览","因子管理","因子挖掘","分析验证","因子组合","自主进化",...(marketInfo.currency==="CNY"?["A股因子库"]:[])]
const tab=ref(props.controlPanel?2:0),lab=ref<Item>(),snapshots=ref<Item[]>([]),sid=ref(""),error=ref(""),busy=ref(false),notice=ref("")
const report=ref<Item>(),id=ref(""),query=ref(""),category=ref(""),focus=ref(""),preview=ref<Item>(),versions=ref<Item[]>([])
const edit=ref<Item>({name:"",category:"自定义",expr:"pct(tr,20) / std(ret,60)",enabled:true})
const fields=ref("tr,ret,volume,amount,range_pct,gap"),windows=ref("5,10,20,60,120"),ops=ref("cross,corr,z,reverse,smooth,change"),score=ref("20,15,15,10,10,10,5,5,5,5")
const integrity=ref<Item>()
const population=ref(8),generations=ref(2),seed=ref(311),horizon=ref(20),manual=ref<Record<string,number>>({})
const states:Record<string,string>={running:"计算中",queued:"等待计算",done:"已完成",paused:"暂停",failed:"失败",cancelled:"已停止"}
const active=computed(()=>lab.value?.studies.find((s:Item)=>["running","queued","paused"].includes(s.state)))
const filtered=computed(()=>lab.value?.catalog.filter((s:Item)=>(!category.value||s.category===category.value)&&[s.name,s.expr,s.id].join(" ").toLowerCase().includes(query.value.toLowerCase())))
const rows=computed<Item[]>(()=>report.value?.definitions||[])
const current=computed(()=>rows.value.find(d=>d.id===focus.value)||rows.value[0])
const mix=computed(()=>report.value?.combo)
const categories=computed<string[]>(()=>Array.from(new Set<string>(lab.value?.catalog.map((s:Item)=>s.category))))
const counts=computed(()=>categories.value.map(name=>({name,n:lab.value?.catalog.filter((x:Item)=>x.category===name).length})).sort((a,b)=>b.n-a.n))
const series=(a:number[])=>{
 const min=Math.min(...a,0),max=Math.max(...a,0)
 return a.map((n,i)=> (i*600/Math.max(1,a.length-1))+","+(120-110*(n-min)/(max-min||1))).join(" ")
}
function navLine(values:number[]){
 const all=[...mix.value.results.fixed.curve,...mix.value.results.fixed.baseline]
 const low=Math.min(...all),range=Math.max(...all)-low||1
 return values.map((v,i)=>(i*600/(values.length-1))+","+(124-110*(v-low)/range)).join(" ")
}
const splits=(v:string)=>v.split(/[,，]/).map(x=>x.trim())
const config=(custom=false)=>({snapshot:sid.value,horizon:horizon.value,seed:seed.value,population:population.value,generations:generations.value,windows:splits(windows.value).map(Number),fields:splits(fields.value),operators:splits(ops.value),weights:splits(score.value).map(Number),manual:custom?manual.value:{}})
const post=(url:string,body:any={})=>props.api<Item>("factors/"+url,{method:"POST",body:JSON.stringify(body)})
async function guard(fn:()=>Promise<void>){
 if(busy.value)return
 busy.value=true;error.value="";notice.value=""
 try{await fn()}catch(e){error.value=String(e)}finally{busy.value=false}
}
async function select(jid:string){
 if(!jid)return
 const res=await props.api<Item>("factors/studies/"+jid)
 id.value=jid;report.value=res.report;integrity.value=res.integrity;focus.value=""
}
async function reload(){
 const pending=active.value?.id
 const data=await props.api<Item>("factors")
 lab.value=data
 const newest=data.studies.find((s:Item)=>s.state==="done")
 if(newest&&(newest.id===pending||!id.value||!data.studies.some((x:Item)=>x.id===id.value)))await select(newest.id)
}

onMounted(()=>{
 guard(async()=>{
 snapshots.value=await props.api<Item[]>("snapshots")
 await reload()
 sid.value=report.value?.meta.snapshot||lab.value?.policy.config.snapshot||snapshots.value.find(d=>d.point_in_time)?.snapshot||""
 })

})

function open(row:Item,copy=false){
 edit.value={name:row.name+(copy?" 副本":""),category:row.category,expr:row.expr,enabled:copy||row.enabled!==false,...(!copy&&row.code?{code:row.code,revision:row.revision}:{})}
 versions.value=[];preview.value=undefined;tab.value=1
 if(!copy&&row.code)guard(async()=>{versions.value=await props.api<Item[]>("factors/versions/"+row.code)})
}
function save(){
 guard(async()=>{
 const saved=await post("versions",edit.value)
 await reload();edit.value={name:saved.name,expr:saved.expr,category:saved.category,code:saved.code,revision:saved.revision,enabled:saved.enabled}
 versions.value=await props.api<Item[]>("factors/versions/"+saved.code)
 notice.value="已保存研究版本 v"+saved.revision
 })
}
function submit(custom=false){
 guard(async()=>{await post("studies",config(custom));tab.value=2;await reload()})
}
function control(action:string){
 guard(async()=>{await post("studies/"+active.value.id+"/"+action);await reload()})
}
async function download(){
 await guard(async()=>{
  const study=await props.api<Item>("factors/studies/"+id.value)
  const url=URL.createObjectURL(new Blob([JSON.stringify(study,null,2)],{type:"application/json"}))
  const link=document.createElement("a")
  link.href=url; link.download="factor-"+study.id+".json"; link.click()
  window.setTimeout(()=>URL.revokeObjectURL(url),3000)
 })
}
function inspect(row:Item){focus.value=row.id;tab.value=3}
const short=(s:string)=>timeNo(s,lab.value?.studies?.find((x:Item)=>x.id===s)?.created)
const labels:Record<string,string>={fixed:"固定权重",dynamic:"动态 ICIR",ai:"岭回归排序"}
onKpi(['factor'],()=>{if(!busy.value)return reload().catch(e=>error.value=String(e))})
</script>
<template>
<div class="flab">
<section class="card">
 <div class="top"><h2>因子研究工作台</h2><span class="flag ice">日线 · 仅研究</span></div>
 <div v-if="!controlPanel" class="row fnav"><button v-for="(title,i) in tabs" :key="title" :aria-pressed="tab===i" :class="{plain:tab!==i}" @click="tab=i">{{title}}</button></div>
 <div class="row" v-if="lab&&tab!==6">
 <label>计算输入 <select aria-label="研究快照" v-model="sid" @change="preview=undefined"><option value="" disabled>选择逐日成分快照</option><option v-for="s in snapshots" :key="s.snapshot" :value="s.snapshot" :disabled="!s.point_in_time">{{s.start}} 至 {{s.end}} · {{s.symbols.length-1}} 股 · {{timeNo(s.snapshot,s.created)}} {{s.point_in_time?"":"缺成分"}}</option></select></label>
 <label v-if="report">研究结果 <select aria-label="研究结果" :value="id" @change="(e)=>guard(()=>select((e.target as HTMLSelectElement).value))"><option v-for="s in lab.studies.filter((v:Item)=>v.state==='done')" :value="s.id" :key="s.id">{{timeNo(s.id,s.created)}}</option></select></label>
 <span v-if="active" class="flag amber">{{active.note}}</span>
 </div>
 <button v-if="report" class="plain" @click="download">导出因子证据</button>
 <small v-if="report">结果快照 {{report.meta.snapshot}} · 截至 {{report.meta.end}} · {{report.horizon}} 日目标 · {{report.meta.source}}</small>
 <p v-if="integrity?.verified">已核对研究摘要及 {{integrity.matrices}} 个关联矩阵<span v-if="integrity.legacy" class="amber"> · 旧版封存结果仅供诊断。组合可能含未通过项，旧版消融未重训，收益增益未经确认。</span></p>
 <p v-if="report?.audit">训练标签截至 {{report.audit.train_last_label}} · 隔离 {{report.audit.embargo}} 个交易日 · 筛选标签截至 {{report.audit.screen_last_label}} · 历史留出自 {{report.audit_start}} 起</p>
 <p v-if="report&&sid!==report.meta.snapshot" class="amber">计算输入与结果快照不同。下方统计对应已完成的研究。</p>
 <p v-if="error" class="alert" role="alert">{{error}}</p><p v-else-if="notice" class="mint">{{notice}}</p>
</section>
<CnFactorLibrary v-if="tab===6" :api="api" :editable="editable"/>
<template v-else-if="lab">
<section class="card" v-if="tab===0">
 <div class="facts"><span>研究目录<b>{{lab.catalog.length}}</b></span><span>本轮计算<b>{{report?.total??"—"}}</b></span><span>自动发现<b class="ice">{{report?.created_count??"—"}}</b></span><span>通过初筛<b>{{report?.passed??"—"}}</b></span><span>有效 / 正式<b>{{report?report.effective+" / "+report.formal:"—"}}</b></span><span>持续衰减<b class="amber">{{report?rows.filter(d=>d.decline).length:"—"}}</b></span></div>
 <div class="fpair">
 <div><h2>研究目录分布</h2><div class="fbar" v-for="v in counts" :key="v.name"><span>{{v.name}}</span><i :style="{width:v.n/counts[0].n*100+'%'}"></i><b>{{v.n}}</b></div></div>
 <div v-if="report"><h2>研究评分 · 前六项</h2><button v-for="d in rows.slice().sort((a,b)=>b.score-a.score).slice(0,6)" class="fbar plain" :key="d.id" @click="inspect(d)"><span>{{d.name}}</span><i :style="{width:d.score+'%'}"></i><b>{{d.score}}</b></button><p>{{report.veto.join(" · ")}}</p></div>
 <div v-else><h2>开始第一轮研究</h2><p>选择包含历史成分的日线快照，在训练段发现公式，通过验证段筛选，再对研究组合滚动回放。</p><button @click="tab=2">配置挖掘</button></div>
 </div>
 <p v-if="report?.history&&report.history.end<=report.meta.end">SPX 指数单独研究 · {{report.history.start}} 至 {{report.history.end}} · {{report.history.n}} 期 · 250 日趋势与随后 20 日指数收益 IC {{decimal(report.history.trend_ic)}}</p>
 <p v-else-if="report?.history" class="amber">历史指数末日 {{report.history.end}} 晚于快照末日 {{report.meta.end}}，已隔离该诊断。</p>
 <p v-if="report?.prospective">{{report.prospective.state==='BLOCKED'?'暂不登记 · '+report.prospective.reason:'前瞻观察到期日 '+report.prospective.maturity}} · 未成熟样本 {{report.audit.pending_labels}} · 预警 {{report.audit.alerts}} 项</p>
 <details><summary>数据条件与补采需求</summary><p v-for="(field,k) in lab.needs" :key="k">{{k}} · {{field}} · 当前日线快照不含该输入</p></details>
</section>
<template v-if="tab===1">
<section v-if="editable" class="card">
 <div class="top"><h2>{{edit.code?"编辑因子 · v"+edit.revision:"新建研究因子"}}</h2><button class="plain" @click="open({name:'',category:'自定义',expr:''})">新建</button></div>
 <div class="row" @input="preview=undefined"><input aria-label="因子名称" v-model.trim="edit.name" placeholder="因子名称" maxlength="50"/><input aria-label="因子分类" v-model.trim="edit.category" maxlength="20"/><input class="formula" aria-label="因子公式" v-model.trim="edit.expr" maxlength="384"/><label><input type="checkbox" v-model="edit.enabled"/> 参与研究</label></div>
 <div class="row"><button class="plain" :disabled="busy||!sid||!edit.expr" @click="guard(async()=>{preview=await post('preview/'+sid,{...edit,name:edit.name||'预览'})})">校验并预览</button><button :disabled="busy||!edit.name||!edit.expr" @click="save">保存新版本</button>
 <button v-for="v in versions.filter(x=>x.revision!==edit.revision)" :key="v.revision" class="plain" @click="edit={...edit,name:v.name,expr:v.expr,category:v.category,enabled:v.enabled};preview=undefined">载入 v{{v.revision}}</button></div>
 <details><summary>字段与受控算子</summary><p>{{lab.fields.join(" · ")}}</p><p>{{lab.operators.join(" · ")}}</p><p>tr 为含分红拆股的累计总回报指数，volume 为拆股统一口径的原快照成交量。例：pct(tr,20) / std(ret,20)</p></details>
 <template v-if="preview"><p>依赖 {{preview.definition.fields.join(" · ")}}　窗口 {{preview.definition.window}}　{{preview.definition.canonical}}</p>
 <div class="scroll limited"><table><thead><tr><th>交易日</th><th v-for="s in preview.axis" :key="s">{{s}}</th></tr></thead><tbody><tr v-for="(a,i) in preview.values" :key="i"><td>{{preview.dates[i]}}</td><td v-for="(v,j) in a" :key="j">{{decimal(v,6)}}</td></tr></tbody></table></div></template>
</section>
<section class="card"><div class="row"><input type="search" aria-label="目录查询" placeholder="名称、公式、编号" v-model.trim="query"/><select aria-label="目录分类" v-model="category"><option value="">全部分类</option><option v-for="c in categories" :key="c">{{c}}</option></select><span>{{filtered.length}} 项</span></div>
<div class="scroll limited"><table><thead><tr><th>名称</th><th>分类</th><th>版本</th><th>状态</th><th>表达式</th><th>依赖字段</th><th>窗口</th><th v-if="editable">操作</th></tr></thead>
<tbody><tr v-for="s in filtered" :key="s.code"><td :title="s.code">{{s.name}}</td><td>{{s.category}}</td><td>v{{s.revision}}</td><td>{{s.enabled?'候选':'停用'}}</td><td>{{s.expr}}</td><td>{{s.fields.join(' · ')}}</td><td>{{s.recursive?"递归":s.window}}</td><td v-if="editable"><button class="plain" @click="open(s)">编辑</button> <button class="plain" @click="open(s,true)">复制</button></td></tr></tbody></table></div></section>
</template>
<a v-if="tab===2&&!controlPanel" class="link" href="#/runtime?tab=factors">控制面板 · 因子挖掘与增量调度</a>
<section class="card" v-if="tab===2&&controlPanel">
<h2>搜索预算与验证范围</h2>
<div class="row"><label>预测周期 <select v-model.number="horizon"><option v-for="h in [1,3,5,10,20,60,120,250]" :value="h" :key="h">{{h}} 日</option></select></label>
<label>每代候选 <input type="number" min="1" max="32" v-model.number="population"/></label><label>代数 <input type="number" min="1" max="8" v-model.number="generations"/></label><label>随机种子 <input type="number" v-model.number="seed"/></label></div>
<div class="fparams"><label>输入字段<input v-model="fields"/></label><label>搜索算子<input v-model="ops"/></label><label>回看窗口<input v-model="windows"/></label><label>十维评分权重<input v-model="score"/></label></div>
<p>依次配置预测、稳定性、风险调整收益、市场环境、独立性、成本后收益、参数稳健性、经济逻辑、覆盖和计算复杂度。未核验项不加分。每批限 64 个新候选，遇模型训练自动让出资源。</p>
<div v-if="editable" class="row"><button :disabled="!!active||busy||!sid" @click="submit()">启动挖掘</button>
<template v-if="active"><button class="plain" @click="control(active.state==='paused'?'continue':'pause')">{{active.state==='paused'?'恢复':'暂停'}}</button><button class="plain" @click="control('stop')">停止任务</button></template>
<button class="plain" :disabled="busy||!sid" @click="guard(async()=>{await post('policy/'+lab!.policy.version+'/'+!lab!.policy.enabled,config());await reload()})">{{lab.policy.enabled?"关闭增量调度":"启用增量调度"}}</button></div>
<p>调度只跟随同一自动计划追加的快照，不自动批准交易。{{lab.policy.enabled?'已绑定 '+lab.policy.config.snapshot:'当前关闭'}}</p>
</section>


<section class="card" v-if="[3,4,5].includes(tab)&&!report"><p>暂无已完成的研究。</p><button @click="tab=2">进入挖掘配置</button></section>
<template v-if="report">
<section class="card" v-if="tab===3">
<div class="top"><h2>验证段 · {{report.validation_start}} 起</h2><select aria-label="分析因子" v-model="focus"><option value="" disabled>选择分析对象</option><option v-for="s in rows" :key="s.id" :value="s.id">{{s.name}}</option></select></div>
<template v-if="current">
<div class="row"><strong>{{current.name}}</strong><span class="ice">{{current.expr}}</span><span class="flag amber">{{current.direction===1?"正向":"反向"}}</span><button v-if="editable&&!current.model" class="plain" @click="open(current,true)">另存为候选</button></div>
<p v-if="current.model">训练段自编码器 · {{current.model.train_rows}} 行 · {{current.model.epochs}} 轮 · {{current.model.inputs.length}} 项输入 · {{current.model.model}}</p>
<p v-if="current.time_series">市场环境按时间序列另行评估 · {{marketInfo.benchmark}} 未来 {{report.horizon}} 日收益 IC {{decimal(current.time_series[report.horizon])}}</p>
<p>{{current.veto.join(" · ")||"等待独立验证"}}　校正 p 值 {{decimal(current.adjusted)}} · {{current.periods}} 个不重叠样本</p>
<template v-if="current.audit">
<div class="facts"><span>历史留出 Rank IC<b>{{decimal(current.audit.rank)}}</b></span><span>留出校正 p 值<b>{{decimal(current.audit.adjusted)}}</b></span><span>筛选 FDR 校正<b>{{decimal(current.fdr)}}</b></span><span>最大相关度<b>{{decimal(current.dependence)}}</b></span><span>缺失 / 插补<b>{{current.missing.unavailable}} / {{current.missing.imputed}}</b></span></div>
<p v-if="current.auxiliary">{{current.auxiliary.role}} · 原始值 Rank IC {{decimal(current.auxiliary.rank)}} · 仅评估辅助用途</p>
<p v-if="current.sensitivity">邻近参数 Rank IC <span v-for="(v,k) in current.sensitivity" :key="k">　{{k}} 日 {{decimal(v as number)}}</span></p>
<p v-if="current.audit.interval">留出期 Rank IC 的 95% 分块区间为 {{decimal(current.audit.interval.low)}} 至 {{decimal(current.audit.interval.high)}}，块长 {{current.audit.interval.block}} 个交易日。</p>
<h2>成熟窗口监测 · 信号截至 {{current.audit.last_origin}}</h2>
<p v-if="current.alerts.length" class="amber">{{current.alerts.join(' · ')}}</p>
<div class="scroll"><table><thead><tr><th>窗口</th><th>IC</th><th>Rank IC</th><th>ICIR</th><th>高低组差</th><th>覆盖率</th><th>非重叠样本</th><th>可评估性</th></tr></thead>
<tbody><tr v-for="(a,k) in current.monitor" :key="k"><td>{{k}} 日</td><td class="af-number">{{decimal(a.ic)}}</td><td class="af-number">{{decimal(a.rank)}}</td><td class="af-number">{{decimal(a.icir)}}</td><td class="af-number">{{pct(a.spread)}}</td><td class="af-number">{{pct(a.coverage)}}</td><td>{{a.periods}}</td><td>{{a.sufficient?'可观察':'样本不足'}}</td></tr></tbody></table></div>
</template>
<div class="fpair"><div>
<h2>60 日滚动 Rank IC</h2>
<svg v-if="current.rolling.length" viewBox="0 0 600 138" class="fcurve" aria-label="滚动相关性"><polyline :points="series(current.rolling)" fill="none" stroke="var(--ice)" stroke-width="3"/></svg>
<p v-else>有效截面不足</p>
<small>每 10 日取样 · 最近 {{decimal(current.rolling.at(-1))}} · 各段 {{current.blocks.map((v:number)=>decimal(v)).join(' / ')}}</small></div>
<div><h2>五组收益 · 低到高</h2><div class="facts"><span v-for="(v,i) in current.groups" :key="i">第 {{Number(i)+1}} 组<b>{{pct(v)}}</b></span></div>
<p>{{current.groups.length?'高低组差 '+pct(current.spread):'成分数量或有效分组不足'}} · 仅作统计，不含交易费用</p>
<span v-for="(v,k) in current.regimes" :key="k">{{k}} {{decimal(v as number)}}　</span></div></div>
<details v-if="current.grouped?.periods"><summary>分组明细 · {{current.grouped.periods}} 个不重叠区间 · 理论收益</summary>
<div class="scroll"><table><thead><tr><th>分组</th><th>平均股数</th><th>平均收益</th><th>等权超额</th><th>波动率</th><th>累计收益</th><th>最大回撤</th></tr></thead>
<tbody><tr v-for="(v,i) in current.groups" :key="i"><td>第 {{Number(i)+1}} 组</td><td class="af-number">{{decimal(current.grouped.count[i],1)}}</td><td class="af-number">{{pct(v)}}</td><td class="af-number">{{pct(current.grouped.excess[i])}}</td><td class="af-number">{{pct(current.grouped.volatility[i])}}</td><td class="af-number">{{pct(current.grouped.cumulative[i])}}</td><td class="af-number">{{pct(current.grouped.drawdown[i])}}</td></tr></tbody></table></div></details>
<div class="scroll"><table><thead><tr><th>周期</th><th>日数</th><th>IC</th><th>Rank IC</th><th>Rank IC 标准差</th><th>ICIR</th><th>正向比例</th></tr></thead>
<tbody><tr v-for="(a,k) in current.decay" :key="k"><td>{{k}} 日</td><td>{{a.days}}</td><td class="af-number">{{decimal(a.ic)}}</td><td class="af-number">{{decimal(a.rank)}}</td><td class="af-number">{{decimal(a.sd)}}</td><td class="af-number">{{decimal(a.icir)}}</td><td class="af-number">{{pct(a.positive)}}</td></tr></tbody></table></div>
</template>
<h2>因子筛选记录</h2>
<div class="scroll limited"><table><thead><tr><th>名称</th><th>状态</th><th>评分</th><th>覆盖</th><th>训练 Rank IC</th><th>验证 Rank IC</th><th>净收益</th><th>最大回撤</th><th>参照项</th><th>筛选依据</th></tr></thead>
<tbody><tr v-for="a in rows" :key="a.id"><td><button class="plain" @click="inspect(a)">{{a.name}}</button></td><td>{{a.status}}</td><td>{{a.score}}</td><td class="af-number">{{pct(a.coverage)}}</td><td class="af-number">{{decimal(a.initial)}}</td><td class="af-number">{{decimal(a.rank)}}</td><td class="af-number">{{pct(a.backtest?.metrics.net_return)}}</td><td class="af-number">{{pct(a.backtest?.metrics.max_drawdown)}}</td><td>{{a.duplicate||'—'}}</td><td>{{a.veto.join(' · ')||'待复核'}}</td></tr></tbody></table></div>
</section>
<template v-if="tab===4">
<section class="card">
<h2>历史滚动回放 · {{report.audit_start}} 起</h2>
<p>按月末排序，下一交易日开盘模拟成交。冻结或缺少成交时不作超额比较。研究回放不能代替独立模拟观察。</p>
<template v-if="mix.results">
<div class="facts"><span>成熟预测<b>{{mix.n}}</b></span><span>方向命中率<b>{{pct(mix.accuracy)}}</b></span><span>多数类对照<b>{{pct(mix.majority)}}</b></span><span>Brier<b>{{decimal(mix.brier)}}</b></span><span>同池等权<b>{{pct(mix.base.net_return)}}</b></span></div>
<p v-if="mix.contribution">ROC-AUC {{decimal(mix.auc)}} · 训练期先验 Brier {{decimal(mix.baseline_brier)}} · 收益均方误差 {{decimal(mix.mse,6)}}</p>
<div class="scroll"><table><thead><tr><th>策略</th><th>成本前收益</th><th>净收益</th><th>年化</th><th>最大回撤</th><th>夏普</th><th>换手倍数</th><th>佣金与滑点 {{marketInfo.currency}}</th><th>1 倍超额</th><th>2 倍超额</th><th>3 倍超额</th><th>状态</th></tr></thead>
<tbody><tr v-for="(a,k) in mix.results" :key="k"><template v-if="a"><td>{{labels[k]}}</td><td class="af-number">{{pct(a.gross_return)}}</td><td class="af-number">{{pct(a.metrics.net_return)}}</td><td class="af-number">{{pct(a.metrics.annual)}}</td><td class="af-number">{{pct(a.metrics.max_drawdown)}}</td><td class="af-number">{{decimal(a.metrics.sharpe,2)}}</td><td class="af-number">{{decimal(a.metrics.turnover,2)}}</td><td class="af-number">{{decimal(a.metrics.fee_usd+a.metrics.impact_usd,2)}}</td><td v-for="i in 3" :key="i">{{pct(a.costs[i])}}</td><td>{{a.frozen?'触发冻结':'研究回放'}}</td></template><td v-else>输入缺失，停止回放</td></tr></tbody></table></div>
<div v-if="mix.results.fixed" class="fpair">
 <div><h2>固定组合与等权 · 累计净值</h2>
 <svg viewBox="0 0 600 138" class="fcurve" aria-label="固定与等权净值"><polyline v-for="(a,k) in [mix.results.fixed.curve,mix.results.fixed.baseline]" :key="k" :points="navLine(a)" fill="none" :stroke="k?'var(--amber)':'var(--ice)'" stroke-width="2"/></svg>
 <span class="ice">固定组合</span>　<span class="amber">同池等权</span></div>
 <div><h2>固定组合 · 超额区间</h2><p>20 日分块 · {{mix.results.fixed.interval.reps}} 次重采样</p>
 <p>{{pct(mix.results.fixed.interval.low)}} 至 {{pct(mix.results.fixed.interval.high)}}</p>
 <p>区间包含零、冻结或压力检验失败时，不认可稳定超额。</p></div></div>
 <h2>权重版本与消融</h2><small>每 63 个交易日更新，单项上限 40%，同类上限 55%，单次变化不超过 10 个百分点。{{mix.method||'旧版固定系数置零，仅供诊断。'}}</small>
<div v-if="mix.contribution" class="scroll"><table><thead><tr><th>因子</th><th>误差改善</th><th>准确率改善</th><th>Brier 改善</th><th>Rank IC 改善</th><th>净收益变化</th><th>回撤变化</th><th>历史判断</th></tr></thead>
<tbody><tr v-for="(a,k) in mix.contribution" :key="k"><td>{{rows.find(v=>v.id===k)?.name}}</td><td class="af-number">{{decimal(a.mse_change,8)}}</td><td class="af-number">{{pct(a.accuracy_change)}}</td><td class="af-number">{{decimal(a.brier_change,6)}}</td><td class="af-number">{{decimal(a.rank_change)}}</td><td class="af-number">{{pct(a.net_change)}}</td><td class="af-number">{{pct(a.drawdown_change)}}</td><td>{{a.improved?'观察到改善':'增益未证实'}}</td></tr></tbody></table></div>
<div class="scroll"><table><thead><tr><th>因子</th><th>固定权重</th><th v-for="v in mix.history" :key="v.date">{{v.date}}</th><th>移除后误差变化</th></tr></thead>
<tbody><tr v-for="(name,i) in mix.names" :key="i"><td>{{name}}</td><td class="af-number">{{pct(mix.fixed[i])}}</td><td v-for="v in mix.history" :key="v.date">{{pct(v.weights[i])}}</td><td class="af-number">{{decimal(mix.ablation[mix.ids[i]],8)}}</td></tr></tbody></table></div>
</template><p v-else>{{mix.reason}}</p>
<details><summary>相关性热力图 · 验证段</summary><div class="scroll"><table><thead><tr><th>因子</th><th v-for="key in report.correlation.ids" :key="key">{{rows.find(r=>r.id===key)?.name}}</th></tr></thead><tbody><tr v-for="(vs,j) in report.correlation.matrix" :key="j"><td>{{rows.find(r=>r.id===report!.correlation.ids[j])?.name}}</td><td v-for="(v,k) in vs" :key="k" :style="{backgroundColor:(v>0?'rgba(40,139,231,':'rgba(255,109,104,')+Math.abs(v)*.72+')'}">{{decimal(v,2)}}</td></tr></tbody></table></div></details>
</section>
<section class="card" v-if="editable"><h2>自定义研究组合</h2><p>从当前目录选择 3 至 6 项，每类最多 2 项。输入相对权重，系统按约束归一化。复用挖掘页参数，保留原结果。</p>
<div class="scroll limited"><table><thead><tr><th>选用</th><th>名称</th><th>分类</th><th>相对权重</th></tr></thead><tbody><tr v-for="s in lab.catalog.filter((v:Item)=>v.enabled)" :key="s.id"><td><input type="checkbox" :aria-label="'组合 '+s.name" :checked="s.id in manual" @change="s.id in manual?delete manual[s.id]:manual[s.id]=1"/></td><td>{{s.name}}</td><td>{{s.category}}</td><td><input v-if="s.id in manual" type="number" :aria-label="s.name+' 权重'" min=".01" max="100" v-model.number="manual[s.id]"/><span v-else>—</span></td></tr></tbody></table></div>
<button :disabled="busy||!!active||!sid||Object.keys(manual).length<3||Object.keys(manual).length>6" @click="submit(true)">回放所选组合</button></section>
</template>
<section v-if="tab===5" class="card">
<h2>代际搜索 · {{short(id)}}</h2>
<div class="facts"><span>因子有效值<b>{{report.cells.toLocaleString()}}</b></span><span>计算用时<b>{{decimal(report.calculation,2)}} 秒</b></span><span>研究耗时<b>{{decimal(report.seconds,2)}} 秒</b></span><span>缓存 / 增量<b>{{report.hits}} / {{report.incremental}}</b></span></div>
<div class="scroll"><table><thead><tr><th>代数</th><th>尝试次数</th><th>保留父代</th><th>新增候选</th><th>最佳训练适应度</th></tr></thead><tbody><tr v-for="s in report.search" :key="s.generation"><td>{{s.generation}}</td><td>{{s.attempts}}</td><td>{{s.parents.length}}</td><td>{{s.created}}</td><td class="af-number">{{decimal(s.best)}}</td></tr></tbody></table></div>
<p>多重检验按 {{report.tested}} 项校正。评分只用于研究排序。历史回放不产生模拟交易委托。</p>
<h2>前瞻登记与到期观察</h2>
<p v-if="!lab.observations?.length">{{report.prospective?.reason||'尚无已登记的前瞻截面'}}</p>
<div v-else class="scroll limited"><table><thead><tr><th>研究编号</th><th>登记时间</th><th>决策日</th><th>开盘日</th><th>到期日</th><th>期限</th><th>状态</th><th>已观察因子</th></tr></thead>
<tbody><tr v-for="s in lab.observations" :key="s.study"><td :title="s.study">{{short(s.study)}}</td><td>{{when(s.issued)}}</td><td>{{s.origin}}</td><td>{{s.entry}}</td><td>{{s.maturity}}</td><td>{{s.horizon}} 日</td><td>{{s.result?'已观察':'等待成熟数据'}}</td><td>{{s.result?Object.keys(s.result.rank).length:'—'}}</td></tr></tbody></table></div>
<h2>持续衰减监测</h2><p>验证期后两段 Rank IC 连续为负，标为观察。</p><div class="row"><button v-for="r in rows.filter(v=>v.decline)" :key="r.id" class="plain" @click="inspect(r)">{{r.name}}</button></div></section>
</template>
<section class="card" v-if="tab===5 && lab.profit_feedback">
<h2>盈利验证反馈</h2>
<p v-if="!lab.profit_feedback.length">暂无复核任务</p>
<div v-else class="scroll limited"><table><thead><tr><th>登记时间</th><th>来源编号</th><th>策略</th><th>复核事项</th><th>研究证据</th></tr></thead>
<tbody><tr v-for="v in lab.profit_feedback" :key="v.id"><td>{{when(v.created)}}</td><td :title="v.validation_id">{{timeNo(v.validation_id,v.created)}}</td><td>{{v.strategy}}</td><td :title="v.task">{{v.task}}</td>
<td><button v-if="v.strategy==='factor'" class="plain" :disabled="busy" @click="guard(async()=>{await select(v.validation_id);tab=3})">查看验证</button><span v-else>待关联</span></td></tr></tbody></table></div>
<h2>模拟账户反馈</h2><p>最近 100 条平仓复盘与预测到期记录。未绑定因子版本的事件仅供复核，不计入因子收益或晋级证据。</p>
<p v-if="!lab.simulation_feedback?.length">暂无可核对的账户事件</p>
<div v-else class="scroll limited"><table><thead><tr><th>来源</th><th>账户</th><th>事件序号</th><th>发生时间</th><th>事件</th><th>标的</th><th>已实现盈亏（{{marketInfo.currency}}）</th><th>订单</th></tr></thead>
<tbody><tr v-for="v in lab.simulation_feedback" :key="v.account+'-'+v.seq"><td>{{v.mode==='replay'?'历史回放':'模拟观察'}}</td><td :title="v.account">{{short(v.account)}}</td><td>{{v.seq}}</td><td>{{new Date(Number(v.occurred)).toLocaleString("zh-CN",{hour12:false})}}</td><td>{{v.kind==='REVIEW'?'平仓复盘':'预测到期'}}</td><td>{{v.symbol||'—'}}</td><td class="af-number">{{decimal(v.realized_usd,2)}}</td><td :title="v.order_id">{{v.order_id||'—'}}</td></tr></tbody></table></div>
</section>
<section class="card" v-if="!controlPanel&&(tab===2||tab===5)">
<h2>研究历史</h2><p v-if="!lab.studies.length">还没有研究记录</p>
<div v-else class="scroll"><table><thead><tr><th>编号</th><th>快照</th><th>登记时间</th><th>状态</th><th>最新记录</th><th>操作</th></tr></thead><tbody><tr v-for="v in lab.studies" :key="v.id"><td :title="v.id">{{short(v.id)}}</td><td>{{v.sid}}</td><td>{{when(v.created)}}</td><td>{{states[v.state]}}</td><td>{{v.note}}</td><td><button v-if="v.state==='done'" class="plain" @click="guard(async()=>{await select(v.id);tab=3})">查看结果</button><span v-else>—</span></td></tr></tbody></table></div></section>
</template>
</div>
</template>
<style scoped>
.flab{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--gap);min-width:0}
.flab .card{min-width:0;margin:0;overflow-wrap:anywhere}
.flab .row{flex-wrap:wrap;margin:10px 0}
.fnav button{flex:1 0 max-content;white-space:nowrap}
.fpair,.fparams{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px}
.fbar,.terminal .flab button.fbar{display:grid;grid-template-columns:minmax(75px,1.3fr) minmax(0,2fr) minmax(62px,max-content);gap:10px;align-items:center;text-align:left;margin:4px 0;width:100%;border:0;background:none;padding:3px 0;min-height:28px;font-size:14px}
.fbar i{height:6px;border-radius:3px;background:var(--dq-chart-1)}
.fbar b{text-align:right;color:var(--dq-text-secondary);font-variant-numeric:tabular-nums}
.flab label,.flab select,.flab input{max-width:100%;min-width:0}
.flab label{color:var(--sub)}
.fparams input{width:100%;margin-top:5px}
.flab input[type=number]{width:90px}
.formula{flex:1 1 250px}
.fcurve{width:100%;background:repeating-linear-gradient(#20426b55 0 1px,transparent 1px 25%);border-bottom:1px solid var(--edge)}
.limited{max-height:420px}
.flab details{margin-top:12px}
@media(max-width:800px){.fpair,.fparams{grid-template-columns:minmax(0,1fr);gap:8px}.flab .fnav button{flex-basis:28%}}
</style>
