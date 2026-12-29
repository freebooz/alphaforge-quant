<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, use, type ECharts } from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import { DataZoomComponent, GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, MarkPointComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { Detail } from './validationKpi'
import { money } from './research'
use([BarChart,LineChart,GridComponent,TooltipComponent,LegendComponent,DataZoomComponent,MarkAreaComponent,MarkLineComponent,MarkPointComponent,CanvasRenderer])
const props=defineProps<{detail:Detail;kind:'nav'|'return'|'excess'|'drawdown'|'cost';title:string}>()
const box=ref<HTMLElement>()
let chart:ECharts|undefined, observer:ResizeObserver
function draw(){
  if(!box.value?.clientWidth)return
  chart??=init(box.value)
  chart.resize()
  const d=props.detail, kind=props.kind
  const axis={axisLabel:{color:'#a2bbda',hideOverlap:true},axisLine:{lineStyle:{color:'#315888'}}}
  const common={animation:false,grid:{left:8,right:16,top:36,bottom:38,containLabel:true},
    yAxis:{...axis,type:'value',scale:true,splitLine:{lineStyle:{color:'#20426b',type:'dashed'}}},
    tooltip:{trigger:'axis',renderMode:'richText',confine:true},legend:{top:0,textStyle:{color:'#b6ceec'},icon:'roundRect',itemWidth:13,itemHeight:4}}
  if(kind==='cost'){
    const m=d.metrics
    const steps:{name:string;value:number;offset:number;total:boolean}[]=[]
    let current=0
    function add(name:string,value:number,total=false){
      const start=total?0:current
      current=start+value
      steps.push({name,value,offset:Math.min(start,current),total})
    }
    add('毛利润',m.gross!,true)
    if(m.fee!=null&&m.impact!=null){add('佣金',-m.fee);add('冲击',-m.impact)}
    else add('交易成本',-m.cost!)
    add('交易净利',m.profit!,true)
    if(m.operating!=null){add('运营费',-m.operating);add('最终净利',m.profit!-m.operating,true)}
    // A common offset keeps negative totals and deductions on one stacked axis.
    const floor=Math.min(0,...steps.map(v=>v.offset))
    chart.setOption({...common,legend:{show:false},grid:{...common.grid,top:15,bottom:8},
      xAxis:{...axis,type:'category',data:steps.map(v=>v.name),axisLabel:{...axis.axisLabel,interval:0,rotate:24}},
      yAxis:{...common.yAxis,scale:false,axisLabel:{...axis.axisLabel,formatter:(x:number)=>Number((x+floor).toFixed(2)).toLocaleString()}},
      tooltip:{...common.tooltip,formatter:(args:{dataIndex:number}[])=>{const v=steps[args[0].dataIndex];return v.name+'  '+money(v.value)}},
      series:[{type:'bar',stack:'pnl',barMaxWidth:38,silent:true,itemStyle:{color:'transparent'},data:steps.map(v=>v.offset-floor)},
        {type:'bar',stack:'pnl',barMaxWidth:38,data:steps.map(v=>({value:Math.abs(v.value),
          itemStyle:{color:v.total?(v.value<0?'#ff9d96':'#57adff'):'#ffd391',borderRadius:3}}))}]},true)
    return
  }
  const drawdown=kind==='drawdown',nav=kind==='nav',excess=kind==='excess'
  const n=(value:number)=>Number((nav?value:(value-1)*100).toFixed(nav?5:3))
  const line={type:'line',showSymbol:false,lineStyle:{width:2},symbol:'circle'}
  const color=drawdown?'#ffab92':'#59d9ff'
  const marks=[{name:'降仓',value:d.reduce},{name:'冻结',value:d.freeze}].filter(v=>v.value!=null)
  const trough=d.curve.reduce((a,b)=>a.drawdown>=b.drawdown?a:b)
  const peak=d.curve.filter(p=>p.day<=trough.day&&p.drawdown===0).at(-1)||d.curve[0]
  const series:Record<string,unknown>[]=[{...line,name:drawdown?'窗口回撤':excess?'超额收益':'策略',
    color,areaStyle:{color,opacity:0.10},
    data:d.curve.map(p=>drawdown?-Number((100*p.drawdown).toFixed(3)):excess?n(1+p.nav-p.benchmark!):n(p.nav)),
    ...(drawdown?{markPoint:{symbol:'circle',symbolSize:7,label:{show:false},data:[{type:'min'}]},
     markArea:trough.drawdown>0?{silent:true,itemStyle:{color:'#ff9d961c'},data:[[{xAxis:peak.day},{xAxis:trough.day}]]}:undefined,
     markLine:{symbol:'none',silent:true,label:{position:'insideEndTop',formatter:'{b}',color:'#ffd391'},
      data:marks.map(m=>({name:m.name,yAxis:-100*m.value!,lineStyle:{color:'#eca665',type:'dashed'}}))}}:{})}]
  if(!drawdown&&!excess&&d.benchmark)series.push({...line,name:d.benchmarks?.[d.benchmark]||'基准',color:'#ffd391',
    lineStyle:{width:1.5,type:'dashed'},data:d.curve.map(p=>n(p.benchmark!))})
  chart.setOption({...common,xAxis:{...axis,type:'category',boundaryGap:false,axisLabel:{...axis.axisLabel,showMaxLabel:false},data:d.curve.map(p=>p.day)},
    yAxis:{...common.yAxis,...(drawdown?{max:0,min:(r:{min:number})=>Math.min(-1,r.min*1.07,-(d.freeze||0)*107)}:{}),
      axisLabel:{...axis.axisLabel,formatter:nav?'{value}':'{value}%'}},
    dataZoom:[{type:'inside',zoomOnMouseWheel:'ctrl'},{type:'slider',bottom:3,height:17,showDetail:false,
      borderColor:'#315888',fillerColor:'#318efa45',dataBackground:{lineStyle:{color},areaStyle:{color}}}],
    series},true)
}
onMounted(()=>{observer=new ResizeObserver(draw);observer.observe(box.value!);draw()})
watch(()=>[props.detail,props.kind],draw)
onBeforeUnmount(()=>{observer?.disconnect();chart?.dispose()})
</script>
<template><div ref="box" class="validation-chart" role="img" :aria-label="title"></div></template>
<style scoped>.validation-chart{height:260px;min-width:0}</style>
