// Resolve at initialization so local market-colour preferences survive a new visit.
export function chartTheme(){
  const style=getComputedStyle(document.documentElement)
  const token=(key:string)=>style.getPropertyValue('--dq-'+key).trim()
  const axis={axisLabel:{fontSize:13,fontWeight:500,color:token('axis'),hideOverlap:true},
    splitLine:{lineStyle:{type:'dashed',color:token('grid')}}}
  return {
    color:[1,2,3,5,6,4,7,8,9,10].map(n=>token('chart-'+n)),
    textStyle:{fontFamily:token('font-sans'),color:token('text-primary')},
    legend:{textStyle:{fontSize:14,fontWeight:500,color:token('text-secondary')}},
    categoryAxis:axis,valueAxis:axis,timeAxis:axis,
    tooltip:{confine:true,backgroundColor:token('tooltip'),borderColor:token('border-strong'),
      textStyle:{fontSize:14,color:token('text-primary')}},
    axisPointer:{lineStyle:{color:token('chart-crosshair'),type:'dashed'}},
    candlestick:{itemStyle:{color:token('market-up'),color0:token('market-down'),
      borderColor:token('market-up'),borderColor0:token('market-down')}}
  }
}
