<script setup lang="ts">
import {ref,onMounted,onBeforeUnmount,watch} from 'vue'
import {init,use,type ECharts} from 'echarts/core'
import {BarChart,LineChart,ScatterChart} from 'echarts/charts'
import {GridComponent,TooltipComponent,LegendComponent} from 'echarts/components'
import {CanvasRenderer} from 'echarts/renderers'
use([BarChart,LineChart,ScatterChart,GridComponent,TooltipComponent,LegendComponent,CanvasRenderer])
const props=defineProps<{title:string;axis:string[];values:Record<string,(number|null)[]>;kind?:'line'|'bar'|'scatter'}>()
const box=ref<HTMLElement>()
let chart:ECharts|undefined, observer:ResizeObserver
function draw(){
 if(!box.value?.clientWidth)return
 chart??=init(box.value)
 chart.resize()
 const scatter=props.kind==='scatter'
 const line={lineStyle:{color:'#214675'}}
 const label={color:'#c3dafa',hideOverlap:true}
 chart.setOption({animation:false,color:['#39e6eb','#649aff','#eeb764','#8eadee','#7fd694'],
  tooltip:{trigger:scatter?'item':'axis',confine:true,renderMode:'richText'},
  legend:{show:Object.keys(props.values).length<6,textStyle:{color:'#c3dafa'}},
  grid:{left:54,top:34,right:20,bottom:35},
  xAxis:{type:scatter?'value':'category',data:props.axis,axisLabel:label,splitLine:line},
  yAxis:{type:'value',scale:true,axisLabel:label,splitLine:line},
  series:Object.entries(props.values).map(([name,data])=>({name,type:props.kind||'line',
    showSymbol:false,symbolSize:10,data:scatter?[data]:data,barMaxWidth:20}))
 },true)
}
onMounted(()=>{observer=new ResizeObserver(draw);observer.observe(box.value!);draw()})
watch(()=>[props.values,props.axis],draw)
onBeforeUnmount(()=>{observer?.disconnect();chart?.dispose()})
</script>
<template><section class="card"><h2>{{title}}</h2><div ref="box" style="height:245px;min-width:0" role="img" :aria-label="title"></div></section></template>
