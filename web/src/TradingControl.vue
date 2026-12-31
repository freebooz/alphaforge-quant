<script setup lang="ts">
import { inject as injectScope } from 'vue'
const simulationStorageKey="simulation-account"+injectScope('storageScope',()=> '')()
import { useNumber, timeNo } from "./display"
const numberOf = useNumber()
import {computed,ref,watch} from 'vue'
import {type Api, type Workbench, when} from './research'
import {tradeNames,type Trading} from './runtime'
import Icon from './Icon.vue'

const props=defineProps<{trade:Trading;role:Workbench['role'];api:Api;offline:boolean}>()
const emit=defineEmits<{refresh:[]}>()
type Check={account:string;passed:boolean;token:string;checks:{name:string;ok:boolean;reason:string}[]}
type Position={symbol:string;held:number;locked:number;available:number}
const accounts=computed(()=>props.trade.accounts.filter(a=>['manual','auto','assisted','daily'].includes(a.mode)))
const uid=ref('')
const selected=computed(()=>accounts.value.find(a=>a.id===uid.value))
const permission=computed(()=>['trader','dev'].includes(props.role))
const canClose=computed(()=>permission.value||['research','risk'].includes(props.role))
const check=ref<Check>(),plan=ref<Position[]>()
const confirmText=ref(''),error=ref(''),busy=ref(false),reason=ref('')
const modes:Record<string,string>={daily:'日线模拟',manual:'手动模拟',assisted:'辅助模拟',auto:'自动模拟'}
const states:Record<string,string>={NORMAL:'监控正常',PAUSED:'账户暂停',RESTRICTED:'受限',REDUCE_ONLY:'仅减仓',FAULT:'隔离',EMERGENCY_STOP:'账户冻结'}
function remember(){if(uid.value)sessionStorage.setItem(simulationStorageKey,uid.value)}
function clear(){
 check.value=undefined
 plan.value=undefined
 confirmText.value=''
}
watch(()=>props.trade.version,clear)
watch(uid,()=>{clear();error.value=''})
watch(accounts,list=>{
 const prior=sessionStorage.getItem(simulationStorageKey)
 if(props.trade.account)uid.value=props.trade.account
 else if(!list.some(a=>a.id===uid.value))uid.value=list.find(a=>a.id===prior)?.id||list[0]?.id||''
},{immediate:true})
async function act(action:string){
 if(busy.value)return
 busy.value=true
 error.value=''
 const account=uid.value
 const body={account,version:props.trade.version,token:check.value?.token||'',confirm:confirmText.value}
 const opts={method:'POST',body:JSON.stringify(body)}
 try{
  if(action==='precheck'){
   clear()
   check.value=await props.api<Check>('trading/precheck',opts)
  }else if(action==='flatten-plan'){
   plan.value=await props.api<Position[]>('trading/flatten-plan',opts)
  }else{
   if(action==='resume')await props.api('risk/global/resume',{method:'POST',body:JSON.stringify({version:props.trade.stop.version,reason:reason.value.trim()})})
   else await props.api('trading/'+action,opts)
   clear()
   emit('refresh')
  }
 }catch(e){error.value=(e as Error).message;clear();emit('refresh')}
 finally{busy.value=false}
}
</script>

<template>
<section class="card rc-trading">
 <div class="rc-line"><h2><Icon name="shield"/>交易控制</h2><strong class="rc-purple">{{offline?'状态待核验':tradeNames[trade.mode]}}</strong>
 <span class="rc-spacer"/><span>仅模拟 · 实盘关闭</span></div>
 <p>授权仅限一个模拟账户。暂停系统、关闭监控或重启服务后，需重新授权。关闭交易将撤销未成交委托并保留持仓。</p>
 <p v-if="trade.external" class="alert">模拟券商尚有 {{trade.external}} 笔未终结委托，撤单以券商回执为准。<a class="link" href="#/journal">查看对账</a></p>
 <div v-if="trade.stop.frozen" class="alert">
  全局冻结生效 · {{trade.stop.reason}}。解冻后须单独恢复账户并重新授权。
  <div class="rc-line" v-if="role==='risk'"><input v-model="reason" maxlength="180" placeholder="填写风控复核理由" aria-label="解冻理由"/>
  <button :disabled="offline||busy||reason.trim().length<2" @click="act('resume')">解除全局冻结</button></div>
  <span v-else>请由独立风控人员复核解冻。</span>
 </div>
 <div class="rc-line" v-if="trade.account">
  <strong>授权账户 · {{accounts.find(a=>a.id===trade.account)?.name||trade.account}}</strong>
  <span v-if="trade.changed">{{when(trade.changed)}}</span>
  <button v-if="permission&&trade.mode==='PAPER_ENABLED'" class="plain" :disabled="busy||offline" @click="act('reduce-only')">切换为仅减仓</button>
  <button v-if="canClose" class="rc-danger" :disabled="busy" @click="act('disable')">关闭交易并撤单</button>
 </div>
 <p class="alert" v-if="error" role="alert">{{error}}</p>
 <div class="rc-line"><h3>模拟账户</h3>
  <select aria-label="交易授权账户" v-model="uid" :disabled="busy||!!trade.account" v-if="accounts.length">
   <option v-for="a in accounts" :key="a.id" :value="a.id">{{a.name}} · {{modes[a.mode]}} · {{a.id.startsWith('daily-')?numberOf(a.id.slice(6)):timeNo(a.id,a.created)}}</option>
  </select>
  <span v-else>暂无可授权账户</span>
  <a class="link" href="#/account" @click="remember()">管理账户</a>
 </div>
 <template v-if="selected">
  <div class="facts"><span>账户状态<b>{{states[selected.status]||selected.status}}</b></span><span>策略<b>{{selected.strategy}}</b></span>
  <span>持仓标的<b>{{selected.positions??'待复核'}}</b></span><span>未成交委托<b>{{selected.orders??'待复核'}}</b></span></div>
  <p v-if="selected.mode==='daily'">日线账户按到期交易日核验行情后撮合。仅减仓时暂停整篮调仓。</p>
  <p v-if="selected.model">模型 · {{selected.model}}</p>
  <p v-if="selected.mode==='manual'">手动账户仅允许人工委托，不执行模型策略。</p>
  <div class="rc-line" v-if="permission">
   <button :disabled="busy||offline||trade.stop.frozen||trade.mode==='PAPER_ENABLED'" @click="act('precheck')">执行交易预检</button>
   <button class="plain" :disabled="busy||offline" @click="act('flatten-plan')">预览平仓计划</button>
   <span>预览不提交委托</span>
  </div>
  <p v-else>开启模拟交易需要模拟交易员权限。</p>
  <template v-if="check&&check.account===uid">
   <h3>预检结果 · {{check.passed?'已通过，请在 45 秒内确认':'未通过，交易权限保持不变'}}</h3>
   <div class="rc-checks"><div v-for="item in check.checks" :key="item.name"><span>{{item.name}}</span> <strong :class="item.ok?'rc-ok':'rc-warn'">{{item.reason}}</strong></div></div>
   <form v-if="check.passed&&!trade.stop.frozen" class="rc-line" @submit.prevent="act('enable')">
    <label>确认授权 {{selected.name}} <input v-model="confirmText" autocomplete="off" placeholder="输入“开启模拟交易”" /></label>
    <button :disabled="busy||offline||confirmText!=='开启模拟交易'">确认开启模拟交易</button>
   </form>
  </template>
  <template v-if="plan">
   <h3>平仓计划 · 只读预览</h3>
   <p v-if="!plan.length">当前无持仓。</p>
   <div class="scroll" v-else><table><thead><tr><th>标的</th><th>持仓</th><th>已锁定</th><th>可卖数量</th></tr></thead>
   <tbody><tr v-for="p in plan" :key="p.symbol"><td>{{p.symbol}}</td><td>{{p.held}}</td><td>{{p.locked}}</td><td>{{p.available}}</td></tr></tbody></table></div>
   <a class="link" href="#/signals" @click="remember()">前往信号与委托核对</a>
  </template>
 </template>
</section>
</template>
