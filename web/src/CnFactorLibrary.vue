<script setup lang="ts">
import {computed,onMounted,ref} from 'vue'
import type {Api} from './research'
type Row=Record<string,any>
const props=defineProps<{api:Api,editable:boolean}>()
const groups:Record<string,string>={Alpha101:'量价',Growth:'成长',Liquidity:'流动性',Momentum:'动量',Quality:'质量',Reversal:'反转',Risk:'风险',Size:'规模',Value:'价值'}
const all=ref<Row[]>([]),local=ref<string[]>([]),models=ref<Row[]>([]),result=ref<Row>()
const group=ref(''),search=ref(''),only=ref(false),selected=ref<string[]>([]),symbol=ref('600000'),source=ref('mit'),busy=ref(false),error=ref('')
const mode=ref('none'),savedMode=ref('none')
const portable=ref<string[]>([]),cross=ref<string[]>([]),saved=ref<string[]>([]),panel=ref<Row>(),days=ref(20),advanced=ref(false),feedback=ref("")
async function execute(bind:boolean){
 busy.value=true;error.value='';feedback.value=''
 try{
 const path=bind?'selection':'cross'
 const body=bind?{names:selected.value,mode:mode.value}:{names:selected.value,mode:mode.value,source:source.value,days:days.value}
 const value=await props.api<Row>('factors/cn/'+path,{method:'POST',body:JSON.stringify(body)})
 if(bind){savedMode.value=mode.value;saved.value=value.selected;feedback.value='已更新当前工作空间，新任务生效'}else panel.value=value
 }catch(e){error.value=String(e)}finally{busy.value=false}
}
const filtered=computed(()=>all.value.filter(i=>(!group.value||group.value===i.factor_type)&&(!only.value||local.value.includes(i.factor_name))&&(!advanced.value||portable.value.includes(i.factor_name))&&[i.factor_name,i.factor_type,groups[i.factor_type],i.factor_desc].join(' ').toLowerCase().includes(search.value.toLowerCase().trim())))
const fmt=(v:number|null)=>v==null?'—':v.toFixed(6)
async function load(){
 const [catalog,config]=await Promise.all([props.api<Row>('center/browser/cn/factor-list'),props.api<Row>('factors/cn/local')])
 all.value=catalog.items;local.value=config.names;models.value=config.models;cross.value=config.cross;portable.value=config.portable;saved.value=config.selected;mode.value=savedMode.value=config.mode||'none'
}
onMounted(async()=>{try{await load()}catch(e){error.value=String(e)}})
async function compute(train:boolean){
 busy.value=true;error.value='';result.value=undefined
 try{
 result.value=await props.api<Row>('factors/cn/local',{method:'POST',body:JSON.stringify({symbol:symbol.value,names:selected.value,source:source.value,train})})
 if(train)await load()
 }catch(e){error.value=String(e)}finally{busy.value=false}
}
</script>
<template>
<section class="card cnlib">
 <div class="top"><h2>A 股因子库</h2><span class="flag ice">{{all.length}} 个因子 · {{portable.length}} 个高级训练候选</span></div>
 <div class="row filters"><input aria-label="查询因子" placeholder="搜索名称、分类或说明" v-model="search"><select aria-label="因子分类" v-model="group"><option value="">全部分类</option><option v-for="(label,k) in groups" :key="k" :value="k">{{label}} · {{k}}</option></select><label><input type="checkbox" v-model="only"> 仅单股</label><label><input type="checkbox" v-model="advanced"> 仅高级训练</label><span>{{filtered.length}} 项</span></div>
 <div class="scroll inventory"><table><thead><tr><th>训练选用</th><th>因子名称</th><th>分类</th><th>本地状态</th><th>说明</th></tr></thead>
 <tbody><tr v-for="r in filtered" :key="r.factor_name"><td><input type="checkbox" :aria-label="'选用 '+r.factor_name" :value="r.factor_name" v-model="selected" :disabled="busy||!cross.includes(r.factor_name)||(selected.length>=202&&!selected.includes(r.factor_name))"></td><td>{{r.factor_name}}</td><td>{{groups[r.factor_type]||r.factor_type}}</td><td :class="{mint:local.includes(r.factor_name)}">{{[cross.includes(r.factor_name)?'截面':'目录',local.includes(r.factor_name)?'单股':'',portable.includes(r.factor_name)?'高级训练':''].filter(Boolean).join(' · ')}}</td><td><span class="desc" :title="r.factor_desc">{{r.factor_desc||'—'}}</span></td></tr></tbody></table></div>
 <p v-if="!filtered.length">{{all.length?'没有匹配的因子':'暂无因子数据'}}</p>
 <h3>组合研究 · 已选 {{selected.length}} / 202</h3>
 <div class="row"><button class="plain" v-for="n in selected" :key="n" :disabled="busy" @click="selected=selected.filter(x=>x!==n)">{{n}} ×</button></div>
 <div class="row filters"><input aria-label="证券代码" maxlength="6" v-model="symbol" :disabled="busy"><select aria-label="行情来源" v-model="source" :disabled="busy"><option value="mit">免费历史归档 · MIT 标注</option><option value="free">沪深北收盘 · 仅截面研究</option><option value="shared">含通达信 · 需用途授权</option></select>
 <button v-for="train in [false,true]" :key="String(train)" :disabled="!editable||busy||!selected.length||source==='free'||selected.length>12||selected.some(n=>!local.includes(n))||!/^\d{6}$/.test(symbol)" @click="compute(train)">{{busy?'处理中…':train?'训练并保存模型':'计算与评价'}}</button></div>
 <div class="row filters"><button class="plain" :disabled="busy" @click="selected=[...portable]">全选高级因子</button><label>中性化 <select v-model="mode" :disabled="busy"><option value="none">关闭</option><option value="industry">行业</option><option value="size">市值</option><option value="both">行业与市值</option></select></label><label>截面窗口 <select v-model.number="days"><option v-for="n in [5,20,60]" :key="n" :value="n">{{n}} 日</option></select></label>
 <button :disabled="!editable||busy||!selected.length||selected.length>6" @click="execute(false)">截面评价</button>
 <button :disabled="!editable||busy||(!selected.length&&!saved.length)||selected.some(n=>!portable.includes(n))" @click="execute(true)">{{selected.length?'应用到高级任务':'清除高级任务组合'}}</button>
 <button v-if="saved.length" class="plain" :disabled="busy" @click="selected=[...saved];mode=savedMode">载入已保存组合</button>
 <button v-if="selected.length" class="plain" :disabled="busy" @click="selected=[]">取消勾选</button></div>
 <small>单股最多 12 项，截面每次最多 6 项。高级任务沿用各自行情快照。缺失特征单独标记，按同日中位数填补，全缺时编码为零。当前附加因子（{{saved.length}}） {{saved.join(' · ')||'无'}}</small>
 <p v-if="feedback" class="mint">{{feedback}}</p>
 <small>截面评价每次至多 6 项，使用来源内全部可用股票，按未复权次日收益分五组。每日至少 30 个配对样本，缺字段时不补零。算法为本地版本。</small>
 <template v-if="panel"><h3>{{panel.source==='mit'?'免费历史归档':panel.source==='free'?'沪深北收盘':'授权行情'}} · {{panel.start}} 至 {{panel.end}} · 窗口 {{panel.universe}} 只</h3><small>末日有效报价 · 沪 {{panel.venues.SH}} · 深 {{panel.venues.SZ}} · 北 {{panel.venues.BJ}} · 中性化 {{panel.mode}} · 快照 {{panel.revision.slice(0,12)}}</small>
 <div class="scroll"><table><thead><tr><th>因子</th><th>状态</th><th>日均样本</th><th>有效日</th><th>末次因子日</th><th>IC</th><th>原始 Rank IC</th><th>Rank IC</th><th>秩相关 IR</th><th v-for="i in 5" :key="i">第 {{i}} 组</th><th>高低组差</th></tr></thead>
 <tbody><tr v-for="m in panel.items" :key="m.name"><td>{{m.name}}</td><td>{{m.status}}</td><td>{{m.coverage}}</td><td>{{m.sessions??0}}</td><td>{{m.last||'—'}}</td><td>{{fmt(m.ic)}}</td><td>{{fmt(m.raw?.rankIC)}}</td><td>{{fmt(m.rankIC)}}</td><td>{{fmt(m.ir)}}</td><td v-for="i in 5" :key="i">{{fmt(m.groups?.[i-1])}}</td><td>{{fmt(m.spread)}}</td></tr></tbody></table></div></template>
 <small>本地算法使用未复权日线，最多 1,600 条。以次日收益评价时序秩相关，岭回归按时间先后使用前 80% 训练、后 20% 验证。仅用于研究。</small>
 <p role="alert" class="alert" v-if="error">{{error}}</p>
 <template v-if="result"><h3>{{result.symbol}} · {{result.start}} 至 {{result.day}} · {{result.bars}} 条</h3>
 <div class="scroll"><table><thead><tr><th>因子</th><th>末日值</th><th>有效样本</th><th>时序秩相关</th><th>标准化权重</th></tr></thead><tbody><tr v-for="(m,i) in result.metrics" :key="m.name"><td>{{m.name}}</td><td>{{fmt(m.value)}}</td><td>{{m.samples}}</td><td>{{fmt(m.ic)}}</td><td>{{fmt(result.weights?.[i])}}</td></tr></tbody></table></div>
 <p v-if="result.model_id" class="mint">已保存 · 验证样本 {{result.testCount}} · 平均绝对误差 {{fmt(result.mae)}} · 零预测基准 {{fmt(result.baseline)}} · 样本末日次日预测 {{fmt(result.forecast)}}</p></template>
 <details v-if="models.length"><summary>当前工作空间 · 最近保存的模型（{{models.length}}）</summary><div class="scroll"><table><tbody><tr v-for="m in models" :key="m.model_id"><td>{{m.created}}</td><td>{{m.symbol}}</td><td>{{m.names.join(' · ')}}</td><td><button class="plain" @click="result=m">查看结果</button></td></tr></tbody></table></div></details>
</section></template>
<style scoped>
.cnlib{min-width:0;display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
.inventory{max-height:350px}.cnlib .scroll{overflow:auto}.cnlib :is(td,th){white-space:nowrap}
.inventory th{position:sticky;top:0;background:var(--panel,#102840);z-index:1}
.desc{display:block;max-width:320px;overflow:hidden;text-overflow:ellipsis}
.filters{gap:10px;flex-wrap:wrap}.cnlib input[type=checkbox]{width:16px;height:16px;accent-color:#31bfec}
.cnlib summary{cursor:pointer}.cnlib h3{margin:5px 0}
</style>
