<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import type {Detail} from './validationKpi'
import Chart from './ValidationChart.vue'
import Icon from './Icon.vue'

const props=defineProps<{detail:Detail;empty:string;drawdown?:boolean;group:string}>()
defineEmits<{risk:[]}>()
const mode=ref<'return'|'nav'|'excess'>('return')
const chart=ref<InstanceType<typeof Chart>>()
const panel=ref<HTMLElement>()
const expanded=ref(false)
const hidden=ref('')
const fullscreenError=ref(false)
const kind=computed(()=>props.drawdown?'drawdown':mode.value)
const benchmark=computed(()=>props.detail.benchmark&&mode.value!=='excess'
  ?props.detail.benchmarks?.[props.detail.benchmark]||'基准':'')
const label=computed(()=>props.drawdown?'策略回撤':mode.value==='nav'?'策略净值':mode.value==='return'?'策略收益':'超额收益')
watch(()=>props.detail.benchmark,()=>{if(!props.detail.benchmark&&mode.value==='excess')mode.value='return'})
watch([kind,benchmark],()=>hidden.value='')
function changed(){expanded.value=document.fullscreenElement===panel.value}
async function fullscreen(){
  fullscreenError.value=false
  try{
    if(expanded.value)await document.exitFullscreen()
    else await panel.value?.requestFullscreen()
  }catch{fullscreenError.value=true}
}
onMounted(()=>document.addEventListener('fullscreenchange',changed))
onBeforeUnmount(()=>document.removeEventListener('fullscreenchange',changed))
</script>
<template>
  <section ref="panel" class="validation-plot" :aria-label="drawdown?'回撤水下图':'策略与基准'">
    <div class="plot-tools">
      <h2 v-if="drawdown">回撤（回撤水下图）</h2>
      <select v-else aria-label="图表口径" v-model="mode">
        <option value="return">累计收益走势</option>
        <option value="nav">归一化净值</option>
        <option v-if="detail.benchmark" value="excess">超额收益率</option>
      </select>
      <div v-if="detail.curve.length" class="plot-key">
        <template v-if="benchmark&&!drawdown">
          <button v-for="name in [label,benchmark]" :key="name" class="series-key" :aria-pressed="hidden!==name"
            :title="(hidden===name?'显示':'隐藏')+name" @click="hidden=hidden===name?'':name">{{name}}</button>
        </template>
        <span v-else>{{label}}</span>
      </div>
      <div class="plot-actions">
        <button class="plot-button" v-if="drawdown&&!expanded" aria-label="风险明细" title="风险明细" @click="$emit('risk')"><Icon name="info"/></button>
        <button class="plot-button" :disabled="detail.curve.length<2" title="缩小" aria-label="缩小" @click="chart?.zoom(2)"><Icon name="zoomOut"/></button>
        <button class="plot-button" :disabled="detail.curve.length<2" title="放大" aria-label="放大" @click="chart?.zoom(.5)"><Icon name="zoomIn"/></button>
        <button class="plot-button" :aria-label="expanded?'退出全屏':'全屏'" :title="expanded?'退出全屏':'全屏'" @click="fullscreen">
          <Icon :name="expanded?'close':'expand'"/>
        </button>
      </div>
    </div>
    <small v-if="fullscreenError" role="status">浏览器未允许全屏显示，可使用缩放查看曲线。</small>
    <Chart v-if="detail.curve.length" ref="chart" :hidden-series="hidden" :group="group" :detail="detail" :kind="kind" :expanded="expanded"
      :title="drawdown?'窗口回撤及风险线':label+(benchmark?'与'+benchmark:'')"/>
    <div v-else class="chart-empty">{{empty}} · {{drawdown?'回撤待核验':'需有同一版本的连续净值'}}</div>
    <small v-if="expanded&&detail.curve.length">拖动滑块调整查看区间。{{drawdown?'回撤以窗口内净值高点为基准。':'以窗口初始净值 1 为基准，收益已扣交易成本。'}}</small>
  </section>
</template>
