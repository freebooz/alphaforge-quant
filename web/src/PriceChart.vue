<script setup lang="ts">
import {chartTheme,chartInk} from "./chartTheme"
import {indicator,aggregate,adjusted,performance,correlation} from './priceAnalysis'
import BrowseGrid from './BrowseGrid.vue'
import {params,saveQuery} from './dataNav'
import {onMounted,onBeforeUnmount,watch,ref,computed} from 'vue'
import {init,use,type ECharts} from 'echarts/core'
import {BarChart,CandlestickChart,LineChart} from 'echarts/charts'
import {GridComponent,TooltipComponent,LegendComponent,DataZoomComponent} from 'echarts/components'
import {CanvasRenderer} from 'echarts/renderers'
use([GridComponent,TooltipComponent,LegendComponent,DataZoomComponent,BarChart,CandlestickChart,LineChart,CanvasRenderer])
const props=defineProps<{series:Record<string,any>[][];compare:boolean;closeOnly?:boolean}>()
const host=ref<HTMLElement>(),note=ref('')
const p=params()
const period=ref(p.get('period')||'day'),basis=ref(p.get('basis')||'source'),overlay=ref(p.get('overlay')||'MA'),metric=ref(p.get('metric')||'return')
const metrics:Record<string,string>={return:'区间变化率',norm:'归一化价格',price:'收盘价',volume:'成交量',drawdown:'回撤',volatility:'20 期波动率',excess:'相对首只证券超额变化率',total:'含分红累计收益率'}
const panel=ref<HTMLElement>(),detail=ref<Record<string,any>[]>([])
const onlyClose=computed(()=>props.closeOnly&&!props.compare)
const prepared=computed(()=>props.series.map(rows=>aggregate(adjusted(rows,props.compare&&metric.value==='total'?'back':basis.value),period.value)))
const available=computed(()=>prepared.value.every(rows=>rows.length))
const matrix=computed(()=>available.value?correlation(prepared.value):[])
let chart:ECharts,observer:ResizeObserver
function draw(){
 if(!chart)return
 chart.clear();detail.value=[];note.value=""
 if(!available.value){note.value="当前来源的复权依据不足或区间有缺失，无法按此口径计算。";return}
 const dates=[...new Set(prepared.value.flatMap(a=>a.map(r=>r.date)))].sort()
 const groups=prepared.value.map(a=>new Map(a.map(row=>[row.date,row])))
 const common=dates.findIndex(d=>groups.every(m=>m.get(d)?.close>0))
 note.value=''
 if(props.compare&&common<0){note.value='没有共同的有效收盘日，请调整区间。';return}
 const days=props.compare?dates.slice(common):dates
 const ink=chartInk(),text={color:ink.axis},grid={left:72,right:42,outerBoundsMode:'none'}
 const axis={type:'category',data:days,axisLabel:{...text,hideOverlap:true}}
 const y={type:'value',scale:true,axisLabel:text,splitLine:{lineStyle:{color:ink.grid}}}
 const rows=prepared.value[0],isPct=!['norm','volume','price'].includes(metric.value)
 const bottom=['MACD','RSI','KDJ','ATR','volatility'].includes(overlay.value)
 const lines=props.compare||onlyClose.value?[]:Object.entries(indicator(rows,overlay.value)).map(([name,data])=>({type:'line',showSymbol:false,name,data,xAxisIndex:bottom?1:0,yAxisIndex:bottom?1:0,lineStyle:{width:1.25}}))
 const curves=props.compare?groups.map(m=>performance(days.map(d=>m.get(d)||{close:null,volume:null}),metric.value)):[]
 chart.off('click')
 chart.on('click',e=>{const day=days[e.dataIndex];detail.value=groups.map(g=>g.get(day)).filter(Boolean) as Record<string,any>[]})
 chart.setOption({
  animation:false,legend:{type:'scroll',textStyle:text,top:0,selected:{MA30:false,MA60:false,MA120:false,MA250:false}},tooltip:{trigger:'axis',renderMode:'richText',confine:true},
  axisPointer:{link:[{xAxisIndex:'all'}]},
  grid:props.compare||onlyClose.value?[{...grid,top:46,bottom:75}]:[{...grid,top:44,height:'50%'},{...grid,top:'65%',bottom:72}],
  xAxis:props.compare||onlyClose.value?[axis]:[{...axis,axisLabel:{show:false}},{...axis,gridIndex:1}],
  yAxis:props.compare||onlyClose.value?[{...y,axisLabel:{...text,formatter:props.compare&&isPct?'{value}%':'{value}'}}]:[y,bottom?{...y,gridIndex:1}:{...y,gridIndex:1,axisLabel:{...text,formatter:(n:number)=>(n/10000).toFixed(0)+'万'}}],
  dataZoom:['slider','inside'].map(type=>({type,xAxisIndex:props.compare||onlyClose.value?[0]:[0,1],bottom:6,height:24,textStyle:text,filterMode:'filter'})),
  series:props.compare?groups.map((m,i)=>({type:'line',name:m.get(days[0])!.symbol,showSymbol:false,connectNulls:false,
   data:metric.value==='excess'?curves[i].map((v:number|null,j:number)=>v==null||curves[0][j]==null?null:Number((v-curves[0][j]).toFixed(4))):curves[i]})):
   onlyClose.value?[{type:'line',name:rows[0].symbol+' 收盘价',showSymbol:false,
     connectNulls:false,data:rows.map(r=>r.close)}]:
   [{type:'candlestick',name:rows[0].symbol+' 日线',
     data:rows.map(r=>[r.open,r.close,r.low,r.high].map(v=>v??'-'))},
    ...lines,...(bottom?[]:[{type:'bar',name:'成交量',xAxisIndex:1,yAxisIndex:1,itemStyle:{color:ink.volume},data:rows.map(r=>r.volume)}])]
 })
}
onMounted(()=>{chart=init(host.value!,chartTheme());observer=new ResizeObserver(()=>chart.resize());observer.observe(host.value!);draw()})
watch([prepared,overlay,metric],draw)
watch([period,basis,overlay,metric],()=>saveQuery({period:period.value,basis:basis.value,overlay:overlay.value,metric:metric.value}))
onBeforeUnmount(()=>{observer?.disconnect();chart?.dispose()})
</script>
<template>
 <section class="db-chart db-view" ref="panel">
 <div class="row">
  <label>周期 <select aria-label="K线周期" v-model="period"><option v-for="(v,k) in {day:'日线',week:'周线',month:'月线',quarter:'季线',year:'年线'}" :key="k" :value="k">{{v}}</option></select></label>
  <label v-if="!compare||metric!=='total'">口径 <select aria-label="价格口径" v-model="basis"><option value="source">来源原值</option><option value="front">前复权</option><option value="back">后复权</option></select></label>
  <label v-if="compare">对比 <select v-model="metric" aria-label="对比指标"><option v-for="(v,k) in metrics" :value="k" :key="k">{{v}}</option></select></label>
  <label v-else-if="!onlyClose">技术指标 <select v-model="overlay" aria-label="技术指标"><option v-for="s in ['MA','EMA','BOLL','MACD','RSI','KDJ','ATR','volatility','none']" :key="s" :value="s">{{s==='volatility'?'20 期波动率':s==='none'?'仅价格与成交量':s}}</option></select></label>
  <button class="plain" @click="panel?.requestFullscreen?.()">全屏</button>
 </div>
 <small>{{compare?'以共同有效收盘日开始比较，未匹配日期留空。':'拖动滑块缩放，点击图中数据查看当期明细。'}} 周期汇总仅包含所选区间。{{basis==='source'&&(!compare||metric!=='total')?'保留来源价格，可能已含拆股调整。':'按供应商调整收盘价或快照拆股与分红再投资换算，前复权锚定期末，后复权锚定期初。'}} 下表保留日线原值。</small>
 <p v-if="note">{{note}}</p>
 <div ref="host" style="min-width:0;height:425px" role="img" :aria-label="compare?'多证券收盘价对比':onlyClose?'收盘价走势':'日线 K 线与成交量'"></div>
 <BrowseGrid v-if="detail.length" compact :rows="detail" :fields="{date:'日期',symbol:'证券',open:'开盘',high:'最高',low:'最低',close:'收盘',volume:'成交量'}"/>
 <details v-if="compare&&available"><summary>收益率相关性矩阵 · 共同观测日期</summary><BrowseGrid compact :rows="matrix"/></details>
 </section>
</template>
<style scoped>
.db-chart:fullscreen{padding:20px;background:var(--dq-bg-card-secondary,#102139);overflow:auto;align-content:start}
.db-chart:fullscreen [role=img]{height:68vh!important}
</style>
