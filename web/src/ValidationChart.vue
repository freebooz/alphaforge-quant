<script setup lang="ts">
import {chartTheme,chartInk} from "./chartTheme"
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, use, type ECharts } from 'echarts/core'
import { LabelLayout } from 'echarts/features'
import { BarChart, LineChart } from 'echarts/charts'
import { DataZoomComponent, GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, MarkPointComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { Detail } from './validationKpi'
import { money } from './research'
use([LabelLayout,BarChart,LineChart,GridComponent,TooltipComponent,LegendComponent,DataZoomComponent,MarkAreaComponent,MarkLineComponent,MarkPointComponent,CanvasRenderer])
const props=defineProps<{detail:Detail;kind:'nav'|'return'|'excess'|'drawdown'|'cost';title:string;expanded?:boolean;group?:string;hiddenSeries?:string}>()
const box=ref<HTMLElement>()
let chart:ECharts|undefined, observer:ResizeObserver
let start=0,end=100
function zoom(factor:number){
  const width=Math.min(100,Math.max(100/Math.max(1,props.detail.curve.length-1),(end-start)*factor))
  start=Math.max(0,Math.min(100-width,(start+end-width)/2))
  end=start+width
  chart?.dispatchAction({type:'dataZoom',start,end})
}
defineExpose({zoom})
function draw(){
  if(!box.value?.clientWidth||!box.value.clientHeight)return
  if(!chart){
    chart=init(box.value,chartTheme())
    if(props.group)chart.group=props.group
    chart.on('datazoom',()=>{
      const range=(chart?.getOption().dataZoom as {start:number;end:number}[])?.[0]
      if(range){start=range.start;end=range.end}
    })
  }
  chart.resize()
  const d=props.detail, kind=props.kind
  const ink=chartInk()
  const axis={axisLabel:{color:ink.axis,hideOverlap:true},axisLine:{lineStyle:{color:ink.zero}}}
  const common={animation:false,grid:{left:8,right:16,top:36,bottom:38,containLabel:true},
    yAxis:{...axis,type:'value',scale:true,splitLine:{lineStyle:{color:ink.grid,type:'dashed'}}},
    tooltip:{trigger:'axis',renderMode:'richText',confine:true},legend:{top:0,textStyle:{color:ink.axis},icon:'roundRect',itemWidth:13,itemHeight:4}}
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
          itemStyle:{color:v.total?(v.value<0?ink.negative:ink.strategy):'#ffd391',borderRadius:3}}))}]},true)
    return
  }
  const drawdown=kind==='drawdown',nav=kind==='nav',excess=kind==='excess'
  const compact=box.value.clientWidth<470
  const n=(value:number)=>nav?value:(value-1)*100
  const format=(v:number)=>v==null?'—':nav?v.toFixed(4):v.toFixed(2)+'%'
  const color=drawdown?ink.drawdown:ink.strategy
  const gradient=(rgb:string,alpha:number)=>({type:'linear',x:0,y:0,x2:0,y2:1,colorStops:[
    {offset:0,color:'rgba('+rgb+','+alpha+')'},{offset:1,color:'rgba('+rgb+',0.015)'}]})
  const marks=[{name:'降仓',value:d.reduce},{name:'冻结',value:d.freeze}].filter(v=>v.value!=null)
  const trough=d.curve.reduce((a,b)=>a.drawdown>=b.drawdown?a:b)
  const peak=d.curve.filter(p=>p.day<=trough.day&&p.drawdown===0).at(-1)||d.curve[0]
  const line={type:'line',showSymbol:false,lineStyle:{width:2},symbol:'circle',clip:true}
  const endMarker=(ink:string,background:string,last:number|null|undefined,day=d.curve.at(-1)?.day)=>({
    endLabel:{show:!compact,color:'#fff',backgroundColor:background,padding:[4,5],borderRadius:4,
      fontSize:14,fontWeight:600,formatter:({value}: {value:number})=>(!nav&&value>0?'+':'')+format(value)},
    labelLayout:{moveOverlap:'shiftY'},
    markPoint:{symbol:'circle',symbolSize:9,label:{show:false},itemStyle:{color:ink,borderColor:'#fff',borderWidth:1},
      data:last==null?[]:[{coord:[day,last]}]}
  })
  const values=d.curve.map(p=>drawdown?-100*p.drawdown:excess?p.benchmark==null?null:100*(p.nav-p.benchmark):n(p.nav))
  const series:Record<string,unknown>[]=[{...line,name:drawdown?'策略回撤':excess?'超额收益':nav?'策略净值':'策略收益',
    color,areaStyle:{origin:drawdown?'end':'start',color:drawdown?gradient('255,145,10',.68):gradient('5,171,255',.36)},
    data:values,
    ...(drawdown?{markPoint:{symbol:'circle',symbolSize:9,itemStyle:{borderWidth:1,borderColor:'#fff'},
      label:{show:true,position:'top',color:'#fff',backgroundColor:ink.riskTag,borderRadius:4,padding:[3,5],
        formatter:({value}:{value:number})=>format(value)},data:[{type:'min',precision:8}]},
     markArea:trough.drawdown>0?{silent:true,itemStyle:{color:'#ffab120a'},data:[[{xAxis:peak.day},{xAxis:trough.day}]]}:undefined,
     markLine:{symbol:'none',silent:true,label:{position:'insideEndTop',formatter:'{b}',color:'#ffcc77'},
      data:marks.map(m=>({name:m.name,yAxis:-100*m.value!,lineStyle:{color:'#eba958',type:'dashed'}}))}}:
      endMarker(color,ink.netTag,values.at(-1)))}]
  const benchmarkEnd=d.curve.filter(p=>p.benchmark!=null).at(-1)
  if(!drawdown&&!excess&&d.benchmark)series.push({...line,name:d.benchmarks?.[d.benchmark]||'基准',color:ink.benchmark,
    data:d.curve.map(p=>p.benchmark==null?null:n(p.benchmark)),...endMarker(ink.benchmark,ink.referenceTag,benchmarkEnd?.benchmark==null?null:n(benchmarkEnd.benchmark),benchmarkEnd?.day)})
  const gridLine={show:true,lineStyle:{color:ink.grid,type:'dashed'}}
  const axisStyle={show:true,onZero:false,lineStyle:{color:ink.zero}}
  const tick={...axis.axisLabel,color:ink.axis,fontSize:compact?13:14}
  const zoomRange={start,end,minValueSpan:d.curve.length>1?1:0,filterMode:'filter'}
  chart.setOption({...common,legend:{show:false},grid:{left:compact?60:72,right:compact?43:86,top:16,bottom:props.expanded?72:32,outerBoundsMode:'none'},
    tooltip:{...common.tooltip,axisPointer:{type:'cross'},valueFormatter:format},
    xAxis:{type:'category',boundaryGap:false,axisLine:axisStyle,splitLine:gridLine,
      axisLabel:{...tick,showMinLabel:true,showMaxLabel:true,margin:10},data:d.curve.map(p=>p.day)},
    yAxis:{...common.yAxis,splitNumber:compact?4:6,axisLine:axisStyle,splitLine:gridLine,
      ...(drawdown?{max:0,min:(r:{min:number})=>Math.floor(Math.min(-1,r.min*1.04,-(d.freeze||0)*100,-(d.reduce||0)*100))}:{}),
      axisLabel:{...tick,formatter:format}},
    dataZoom:[{...zoomRange,type:'inside',zoomOnMouseWheel:'ctrl'},{...zoomRange,type:'slider',show:!!props.expanded,bottom:3,height:20,
      showDetail:false,borderColor:'#315888',fillerColor:'#318efa45',dataBackground:{lineStyle:{color},areaStyle:{color}}}],
    series:series.filter(s=>s.name!==props.hiddenSeries)},true)
}
onMounted(()=>{observer=new ResizeObserver(draw);observer.observe(box.value!);draw()})
watch(()=>props.detail,()=>{start=0;end=100;draw()})
watch(()=>[props.kind,props.expanded,props.hiddenSeries],draw)
onBeforeUnmount(()=>{observer?.disconnect();chart?.dispose()})
</script>
<template><div ref="box" class="validation-chart" role="img" :aria-label="title"></div></template>
<style scoped>.validation-chart{height:260px;min-width:0}</style>
