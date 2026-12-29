<script setup lang="ts">
import {onMounted,onUnmounted,ref,watch} from 'vue'
import {init,use,type ECharts} from 'echarts/core'
import {LineChart} from 'echarts/charts'
import {GridComponent,TooltipComponent,LegendComponent} from 'echarts/components'
import {CanvasRenderer} from 'echarts/renderers'
use([LineChart,GridComponent,TooltipComponent,LegendComponent,CanvasRenderer])
const props=defineProps<{points:Record<string,number|null>[],series:string[][],step:number,unit:string}>()
const host=ref<HTMLElement>()
let chart:ECharts|undefined,observer:ResizeObserver|undefined
function render(){
 if(!chart)return
 const colors=['#4be1c4','#6baeff','#ffc86b']
 chart.setOption({
  animation:false,color:colors,
  grid:{top:36,bottom:26,left:10,right:18,containLabel:true},
  legend:{left:5,top:2,textStyle:{color:'#bfd6f1'},itemHeight:7,itemWidth:18},
  tooltip:{trigger:'axis',confine:true,renderMode:'richText',backgroundColor:'#061831',textStyle:{color:'#e3f5ff'}},
  xAxis:{type:'time',axisLabel:{color:'#a8bfdf',hideOverlap:true},axisLine:{lineStyle:{color:'#325477'}}},
  yAxis:{type:'value',min:0,axisLabel:{color:'#a8bfdf',formatter:'{value} '+props.unit},splitLine:{lineStyle:{color:'#214169',type:'dashed'}}},
  series:props.series.map(([key,name])=>({
   name,type:'line',symbol:'circle',symbolSize:4,showSymbol:props.points.length<20,connectNulls:false,
   data:props.points.flatMap((p,i)=>{
    const x=p.at!,y=p[key]
    const gap=i>0&&x-props.points[i-1].at!>props.step*120000
    return [...(gap?[[x-1,null]]:[]),[x,y==null?null:props.unit==='%'?Number((100*y).toFixed(2)):y]]
   })
  }))
 },true)
}
onMounted(()=>{
 chart=init(host.value!)
 observer=new ResizeObserver(()=>chart?.resize())
 observer.observe(host.value!)
 render()
})
watch(()=>[props.points,props.series,props.step],render)
onUnmounted(()=>{observer?.disconnect();chart?.dispose()})
</script>
<template>
<div class="dc-plot" role="img" :aria-label="series.map(s=>s[1]).join('、')+'趋势'">
 <div ref="host" style="height:208px"></div>
 <span v-if="!points.some(p=>series.some(([key])=>p[key]!=null))">此时段暂无采样</span>
</div>
</template>
