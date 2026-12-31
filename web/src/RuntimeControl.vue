<script setup lang="ts">
import {computed,onMounted,onBeforeUnmount,ref,watch} from 'vue'
import Drawer from './Drawer.vue'
import {defineAsyncComponent} from 'vue'
const AIServiceCenter=defineAsyncComponent(()=>import('./AIServiceCenter.vue'))
import Icon from './Icon.vue'
import TradingControl from './TradingControl.vue'
import {type Api,type Page,type Workbench,when} from './research'
import {type Center,type Runtime,type Trading,presets,destinations,tradeNames,stateNames,attention,needs,windowText,sharedWorker} from './runtime'
import './runtime.css'
import {useActivity} from './workspaceActivity'

const props=defineProps<{api:Api;page:Page;section:string;role:Workbench['role']}>()
const emit=defineEmits<{'switch-view':[url:string];refresh:[];trading:[value:Trading|undefined]}>()
defineExpose({refresh})
const data=ref<Runtime>(),error=ref(''),offline=ref(false),saving=ref(false),freezing=ref(false)
const editing=ref<Center>(),selectMode=ref(''),editVersion=ref(0)
const tabs=[
 ['centers','中心总览'],['schedule','自动调度'],['trade','交易控制'],['accounts','账户监控'],
 ['risk','风险控制'],['plan','模拟计划'],['agents','双智能体'],['collect','数据采集'],
 ['factors','因子挖掘'],['training','模型训练'],['strategy','策略调度'],['portfolio','组合管理'],
 ['ai','AI 服务管理'],['dependencies','运行依赖'],['resources','资源监控'],['faults','异常中心'],['records','操作记录']
] as const
const tab=computed(()=>tabs.find(([key])=>key===props.section)?.[0]||'centers')
function choose(key:string){
 if(key!==tab.value)emit('switch-view',key==='centers'?'#/runtime':'#/runtime?tab='+key)
}
const centers=computed(()=>data.value?.centers||[])
const enabled=computed(()=>centers.value.filter(c=>c.enabled).length)
const faults=computed(()=>centers.value.filter(attention))
const trade=computed(()=>data.value?.trading)
const manage=computed(()=>['dev','research'].includes(props.role))
const emergency=computed(()=>manage.value||['risk','trader'].includes(props.role))
const locked=computed(()=>!manage.value||saving.value||offline.value)
const system=computed(()=>data.value?.state)
const running=computed(()=>centers.value.filter(c=>c.state==='运行中').length)
const systemLabel=computed(()=>{
 if(offline.value||!system.value)return '状态待核验'
 if(system.value!=='RUNNING')return stateNames[system.value]
 if(!running.value)return '调度已启用'
 return stateNames.RUNNING
})
const mainAction=computed(()=>system.value==='PAUSED'?'resume':system.value==='STOPPED'?'start':system.value==='DRAINING'?'stop':'pause')
const actions={resume:'恢复运行',start:'启动系统',stop:'安全停止',pause:'暂停系统'}
let seq=0
const feed=useActivity()
watch(()=>[props.page,props.section],()=>{editing.value=undefined})
function update(d:Runtime){
 if(data.value&&(d.version<data.value.version||d.trading.version<data.value.trading.version))return
 if(offline.value&&error.value.startsWith('状态读取失败'))error.value=''
 if(d.version!==data.value?.version)selectMode.value=d.preset
 data.value=d
 emit('trading',d.trading)
 offline.value=false
}
async function refresh(){
 const id=++seq
 try{
  const d=await props.api<Runtime>('runtime',{signal:AbortSignal.timeout(9000)})
  if(id===seq)update(d)
 }catch(e){
  if(id===seq){emit('trading',undefined);offline.value=true;error.value='状态读取失败 · '+(e as Error).message}
 }
}
async function mutate(path:string,extra:Record<string,unknown>={}){
 if(!data.value||locked.value)return
 saving.value=true
 error.value=''
 ++seq
 try{
  const d=await props.api<Runtime>('runtime/'+path,{method:'POST',body:JSON.stringify({version:data.value.version,...extra})})
  ++seq
  update(d)
  editing.value=undefined
 }catch(e){error.value=(e as Error).message;await refresh()}
 finally{saving.value=false}
}
async function freeze(){
 if(freezing.value)return
 freezing.value=true
 error.value=''
 try{
  await props.api('trading/emergency',{method:'POST',signal:AbortSignal.timeout(12000)})
  editing.value=undefined
  emit('refresh')
 }catch(e){error.value='尚未确认冻结，请立即复核 · '+(e as Error).message}
 finally{await refresh();freezing.value=false}
}
function toggle(c:Center){
 return mutate('centers/'+c.key+'/'+(c.enabled?'disable':'enable'))
}
function edit(c:Center){
 editVersion.value=data.value!.version
 editing.value={...c}
}
function save(c:Center){
 return mutate('centers/'+c.key+'/configure',{version:editVersion.value,settings:{start:c.start,end:c.end,priority:c.priority}})
}
function tradingChanged(){refresh();emit('refresh')}
watch([feed.snapshot,feed.status],([value,status])=>{
 if(status==='重连中'){++seq;offline.value=true;emit('trading',undefined)}
 if(value&&status==='已连接'&&!saving.value){++seq;update(value)}
})
onMounted(()=>{
 if(feed.snapshot.value&&feed.status.value==='已连接')update(feed.snapshot.value)
 else void refresh()
})
onBeforeUnmount(()=>{++seq;emit('trading',undefined)})
</script>

<template>
<template v-if="page==='runtime'">
<div class="rc-bar" aria-label="系统控制">
 <div class="rc-cluster">
  <strong :class="!offline&&system==='RUNNING'&&!faults.length?'rc-ok':'rc-warn'" role="status"><i/>{{systemLabel}}</strong>
  <button v-if="manage" :disabled="!data||locked" @click="mutate(mainAction)">{{actions[mainAction]}}</button>
  <span v-if="data&&!offline" class="rc-extra">{{presets[data.preset]}} · {{running}} 个中心运行中</span>
 </div>
 <div class="rc-cluster rc-guard">
  <button class="rc-gate" :class="{frozen:trade?.stop.frozen}" @click="choose('trade')">
   <Icon name="shield"/>{{offline||!trade?'交易待核验':tradeNames[trade.mode]}}<Icon name="right"/>
  </button>
  <button v-if="emergency" class="rc-danger" :disabled="freezing" @click="freeze">{{freezing?'冻结中…':'紧急停止'}}</button>
 </div>
</div>
<div class="wrap rc-stage">
 <div class="rc-line alert" role="alert" v-if="error">{{error}}<button class="plain" @click="error='';refresh()">重新核验</button></div>
 <template v-if="data">
  <section class="card rc-board">
   <div class="rc-line"><h1>控制面板</h1>
    <span v-if="!offline">已启用 {{enabled}} / {{centers.length}} · 排队 {{centers.reduce((n,c)=>n+c.waiting,0)}} · 需检查 {{faults.length}}</span>
    <span class="rc-spacer"/><small>采样 {{when(data.observed)}}</small>
    <button class="plain" @click="refresh">刷新状态</button>
   </div>
   <div class="rc-line rc-config">
    <template v-if="manage">
     <select v-model="selectMode" aria-label="运行模式">
      <option v-for="(label,key) in presets" :key="key" :value="key" :disabled="key==='custom'">{{label}}</option>
     </select>
     <button class="plain" :disabled="locked||selectMode===data.preset||selectMode==='custom'" @click="mutate('preset',{preset:selectMode})">应用模式</button>
     <button class="plain" :disabled="locked||system!=='RUNNING'" @click="mutate('drain')">完成当前任务后停止</button>
     <button class="plain" v-if="system!=='DRAINING'" :disabled="locked||system==='STOPPED'" @click="mutate('stop')">安全停止</button>
    </template>
    <span v-else>当前身份仅可查看运行配置</span>
   </div>
   <p>模式只调整中心开关。暂停或停止保留配置，撤销交易授权并保留持仓。风控、持仓行情、撤单与对账继续工作。</p>
   <p v-if="selectMode!==data.preset" class="rc-warn">{{selectMode==='research'?'启用投研相关六个中心，关闭模拟监控与双 Agent 并撤销交易授权。':selectMode==='monitor'?'仅启用数据和模拟监控，暂停其余中心。':'启用八个中心，保留各中心原有调度与用量限制。'}}</p>
   <nav class="rc-tabs" aria-label="控制面板视图">
    <button class="rc-tab" v-for="[key,title] in tabs" :key="key" :aria-pressed="tab===key" @click="choose(key)">{{title}}</button>
   </nav>
   <template v-if="tab==='centers'||tab==='faults'">
    <p v-if="tab==='faults'&&!faults.length">当前无需要检查的中心。</p>
    <div v-else class="scroll"><table aria-label="中心运行状态">
     <thead><tr><th>中心</th><th>开关</th><th>运行状态</th><th>排队</th><th>当前或最近任务</th><th>进度</th><th>任务更新时间</th><th>操作</th></tr></thead>
     <tbody><tr v-for="c in tab==='faults'?faults:centers" :key="c.key">
      <td><a class="link" :href="'#/'+destinations[c.key]">{{c.name}}</a></td>
      <td><button role="switch" :data-unit="c.key" :aria-label="c.name" :aria-checked="c.enabled" class="rc-switch" :disabled="locked" @click="toggle(c)">{{c.enabled?'开':'关'}}</button></td>
      <td><strong :class="attention(c)?'rc-warn':c.state==='运行中'?'rc-ok':''">{{offline?'待核验':c.state}}</strong></td>
      <td>{{c.waiting}}</td><td><span class="rc-short" tabindex="0" :title="[c.task,c.note].filter(Boolean).join(' · ')">{{c.note||c.task||'—'}}</span></td>
      <td>{{c.progress==null?'—':c.progress+'%'}}</td><td>{{c.stamp?when(c.stamp):'—'}}</td>
      <td><button class="link" @click="edit(c)">设置</button>　<a class="link" :href="'#/'+destinations[c.key]">进入</a></td>
     </tr></tbody>
    </table></div>
   </template>
   <template v-if="tab==='schedule'">
    <p>UTC 时段控制新任务领取，跨日时段可用。共享工作进程按优先级从 1 到 9 调度。采集、研究、训练和模拟计划可在本面板对应页签配置。</p>
    <div class="scroll"><table aria-label="自动调度设置"><thead><tr><th>中心</th><th>允许时段 · UTC</th><th>共享队列优先级</th><th>原自动调度</th><th>新任务</th><th>操作</th></tr></thead>
     <tbody><tr v-for="c in centers" :key="c.key"><td>{{c.name}}</td><td>{{windowText(c)}}</td><td>{{sharedWorker(c)?c.priority:'独立进程'}}</td>
     <td>{{c.native==null?'按任务触发':c.native?'已启用':'未启用'}}</td><td>{{offline?'待核验':c.permitted?'允许调度':'暂停调度'}}</td>
     <td><button class="link" @click="edit(c)">运行设置</button></td></tr></tbody></table></div>
   </template>
   <div class="rc-checks" v-if="tab==='dependencies'"><div v-for="c in centers" :key="c.key"><a class="link" :href="'#/'+destinations[c.key]">{{c.name}}</a><span>{{needs[c.key]}}</span></div></div>
   <div class="facts" v-if="tab==='resources'">
    <span>工作进程内存<b>{{data.resources.memory_mb==null?'—':data.resources.memory_mb+' MiB'}}</b></span>
    <span>可用磁盘<b>{{data.resources.free_bytes==null?'—':(data.resources.free_bytes/1073741824).toFixed(1)}} GiB</b></span>
    <span>训练并发位<b>{{data.resources.training_concurrency}}</b></span>
    <span>GPU<b>{{data.resources.gpu_name||'未上报'}}</b></span><a href="#/resources" class="link">查看资源详情</a>
   </div>
   <template v-if="tab==='records'"><p v-if="!data.records.length">暂无操作记录。</p>
   <div v-else class="scroll"><table aria-label="运行与交易操作记录"><thead><tr><th>操作时间</th><th>对象</th><th>操作</th><th>说明</th></tr></thead>
    <tbody><tr v-for="(r,i) in data.records" :key="i"><td>{{when(r.at_utc)}}</td><td>{{centers.find(c=>c.key===r.job_id)?.name||r.job_id}}</td><td>{{r.action}}</td><td>{{r.note}}</td></tr></tbody>
   </table></div></template>
  </section>
  <TradingControl v-if="tab==='trade'" :trade="data.trading" :role="role" :api="api" :offline="offline" @refresh="tradingChanged"/>
  <AIServiceCenter v-else-if="tab==='ai'" :api="api" :role="role"/>
  <slot v-else :tab="tab" :offline="offline" :runtime="data"/>
 </template>
</div>
<Drawer v-if="editing" :title="editing.name+' · 运行设置'" @close="editing=undefined">
 <div class="rc-drawer">
  <div class="rc-line"><button class="plain" @click="refresh">刷新状态</button>
   <span class="rc-spacer"/><button v-if="emergency" :disabled="freezing" class="rc-danger" @click="freeze">紧急停止</button></div>
  <p v-if="error" role="alert" class="alert">{{error}}</p>
  <form v-if="editing" @submit.prevent="save(editing)">
   <p>{{needs[editing.key]}}</p><p>任务 · {{editing.task||'—'}}　{{editing.note}}</p>
   <fieldset :disabled="locked">
    <template v-if="editing.key!=='simulation'">
     <label>开始小时 · UTC <input type="number" v-model.number="editing.start" min="0" max="23" required></label>
     <label>结束小时 · UTC <input type="number" v-model.number="editing.end" min="0" max="24" required></label>
    </template>
    <label v-if="sharedWorker(editing)">领取优先级（1 最高）<input type="number" v-model.number="editing.priority" min="1" max="9" required></label>
    <p v-if="editing.key==='simulation'">模拟监控全天可用，关闭时撤销交易权限。风控与对账保持运行。</p>
    <button v-else-if="manage" :disabled="editing.start===editing.end">保存调度设置</button>
   </fieldset>
   <a class="link" :href="'#/'+destinations[editing.key]" @click="editing=undefined">查看中心数据 ›</a>
  </form>
 </div>
</Drawer>
</template>
</template>
