<script setup lang="ts">
import ModelNetwork from './ModelNetwork.vue'
import Icon from './Icon.vue'
import {timeNo} from './display'
import {ref,computed} from 'vue'
import TrainingReadiness from './TrainingReadiness.vue'
import type {Api,Archive} from './research'
const props=defineProps<{api:Api;editable:boolean;busy:boolean;active:boolean;history?:Archive;cost:number|null;selectedCreated?:string}>()
const emit=defineEmits<{create:[]}>()
const selected=defineModel<string>('selected',{required:true})
const epochs=defineModel<number>('epochs',{required:true})
const network=defineModel<string>('network',{required:true})
const lookback=defineModel<number>('lookback',{required:true})
const bandBp=defineModel<number>('bandBp',{required:true})
const annualCost=defineModel<string>('annualCost',{required:true})
const useArchive=defineModel<boolean>('useArchive',{required:true})
const offline=defineModel<boolean>('offline',{required:true})
const readiness=ref<InstanceType<typeof TrainingReadiness>>()
const source=computed(()=>props.history?.available&&useArchive.value?'archive':'lean')
const restriction=computed(()=>readiness.value?.restriction??'正在核验训练输入')
const blocked=computed(()=>!!restriction.value||props.busy||props.active||(props.cost??0)>100000000||
 (!selected.value&&source.value==='archive'&&!!props.history?.training_restriction))
function submit(){if(props.editable&&!blocked.value)emit('create')}
</script>
<template>
    <TrainingReadiness ref="readiness" :api="api" :selected="selected" :source="source" :v5="!!network"/>
    <section class="card training-form">
     <div class="top"><h2>实验参数</h2><a href="#/snapshots" class="link">选择训练快照 <Icon name="right"/></a></div>
     <p v-if="selected">已选训练输入 <span :title="selected" tabindex="0">{{timeNo(selected,selectedCreated)}}</span> <button class="link" @click="selected=''">取消选择</button></p>
     <form v-if="editable" class="row" @submit.prevent="submit">
      <label>训练轮数 <input type="number" v-model.number="epochs" min="1" max="50" required/></label>
      <ModelNetwork v-model="network"/>
      <label>时序窗口（日） <input type="number" v-model.number="lookback" min="5" max="60" required/></label>
      <label>震荡阈值（±基点） <input type="number" v-model.number="bandBp" min="12" max="500" required/></label>
      <label>年度运营费（美元） <input aria-label="年度增量运营费" v-model="annualCost" inputmode="numeric" placeholder="未登记" size="9" maxlength="9" pattern="[0-9]{1,9}"/></label>
      <label v-if="!selected&&history?.available"><input type="checkbox" v-model="useArchive"/> 归档子集</label>
      <label v-if="!selected&&(!history?.available||!useArchive)"><input type="checkbox" v-model="offline"/> 仅用缓存</label>
      <button :disabled="blocked" :title="restriction|| (active?'已有训练任务进行中':busy?'正在处理请求':cost!=null&&cost>100000000?'年度增量运营费超出允许范围':'启动实验')">启动实验</button>
     </form>
     <p v-else>需要研究权限才能提交新任务。</p>
     <p v-if="editable&&restriction" role="status" class="notice">当前输入 · {{restriction}}　<a href="#/snapshots" class="link">核对可用快照</a></p>
     <p v-else-if="!selected&&useArchive&&history?.training_restriction" class="notice">归档仅供浏览，{{history.training_restriction}}。<a href="#/sources" class="link">核对数据来源</a></p>
     <p v-else-if="!selected"><small>{{history?.available&&useArchive?'使用历史归档的预选研究池。':'使用 LEAN（引擎示例）样本。'}} 启动时冻结参数，已有结果不受影响。</small></p>
    </section>
</template>
