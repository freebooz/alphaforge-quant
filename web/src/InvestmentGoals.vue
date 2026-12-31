<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed, ref} from 'vue'
import {type Api, when} from './research'
import Grid from './ProfitTable.vue'
const props=defineProps<{api:Api;role?:string}>()
const fields=[
 ['minimum_predictions','最低预测数',1],['minimum_trades','最低成交订单数',1],
 ['observation_days','观察交易日',252],['minimum_excess_return','最低超额收益 %',0],
 ['maximum_drawdown','最大回撤 %',0.0001],['single_trade_risk','单次风险上限 %',0.0001],
 ['significance','检验显著性水平 %',0.0001]
] as const
type Row={revision:number;target:Record<string,number>;approved:number|null;reviewed:string|null;reason:string;digest:string}
const data=ref<{history:Row[];active:null|{revision:number}}>()
const latest=computed(()=>data.value?.history[0])
const form=ref<Record<string,number>>({})
const reason=ref(''),message=ref(''),error=ref(''),busy=ref(false)
async function refresh(){
 try{data.value=await props.api('autonomous/targets');error.value=''}
 catch(e){error.value=String(e)}
}
async function submit(approved?:boolean){
 if(busy.value||!data.value)return
 const row=latest.value
 const review=approved!==undefined
 if(review&&(!row||row.approved!==null||reason.value.trim().length<2))return
 if(review&&!confirm('确认'+(approved?'冻结':'拒绝')+'目标版本 '+row!.revision+'？'))return
 const revision=row?.revision??0
 const target=Object.fromEntries(fields.map(([key],i)=>[key,form.value[key]/(i>=3?100:1)]))
 const body=review?{revision,digest:row?.digest,approved,reason:reason.value.trim()}:
  {revision,target:{...target,fees:'ledger_v4',benchmark:marketInfo.benchmark,comparison:'net_minus_price_return',statistical_test:'paired_daily_t'}}
 busy.value=true
 message.value=error.value=''
 try{
  await props.api('autonomous/targets'+(review?'/review':''),{method:'POST',body:JSON.stringify(body)})
  message.value=review?'已登记审核结论':'已送交独立验证员，审批通过前不生效'
  form.value={};reason.value=''
  await refresh()
 }catch(e){error.value=String(e)}finally{busy.value=false}
}
</script>
<template>
 <details class="goals" @toggle="($event.target as HTMLDetailsElement).open&&refresh()">
  <summary>投资验收目标 · {{data?(data.active?'生效版本 '+data.active.revision:'尚未批准'):'查看与登记'}}{{latest?.approved===null?' · 待审核':''}}</summary>
  <p>按第四版模拟账本扣费，与 {{marketInfo.benchmark}} 价格收益对比。采用单侧配对日收益 t 检验，至少观察 252 个交易日。审核后冻结，仅适用于之后首次预测的版本，不开启交易。</p>
  <p v-if="error" role="alert" class="alert">{{error}}</p><p v-else-if="message" role="status">{{message}}</p>
  <template v-if="data">
   <Grid v-if="data.history.length" :headers="['版本','状态',...fields.map(f=>f[1]),'审核时间','意见','摘要']"
    :rows="data.history.map(r=>[r.revision,r.approved===null?'待审核':r.approved?'批准':'拒绝',...fields.map(([k],i)=>Number((r.target[k]*(i>=3?100:1)).toPrecision(12))),r.reviewed?when(r.reviewed):'—',r.reason||'—',r.digest])"/>
   <form v-if="latest?.approved!==null&&['dev','research'].includes(role||'')" @submit.prevent="submit()">
    <label v-for="([key,label,min],i) in fields" :key="key">{{label}}
     <input type="number" v-model.number="form[key]" :min="min" :max="i>3?99.9999:undefined" :step="i<3?1:0.0001" required/>
    </label>
    <button :disabled="busy||!!error" type="submit">提交独立审核</button>
   </form>
   <div class="row" v-if="latest?.approved===null&&role==='validator'">
    <input aria-label="审核意见" placeholder="填写审核意见" v-model="reason" maxlength="240"/>
    <button :disabled="busy||!!error||reason.trim().length<2" @click="submit(true)">批准并冻结</button>
    <button :disabled="busy||!!error||reason.trim().length<2" @click="submit(false)">拒绝</button>
   </div>
  </template>
 </details>
</template>
<style scoped>
.goals{min-width:0;padding:9px 12px;border:1px solid #2b4964;border-radius:6px}
.goals summary{cursor:pointer;color:var(--ice)}.goals p{color:#c5dbfa;line-height:1.6}
.goals form{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));align-items:end;gap:10px}
.goals label{display:grid;gap:5px}.goals input{min-width:0;width:100%}.goals .row input{flex:1 1 200px}
</style>
