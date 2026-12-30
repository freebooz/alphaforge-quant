// Resolve at initialization so local market-colour preferences survive a new visit.
export function chartTheme(){
  const style=getComputedStyle(document.documentElement)
  const token=(key:string)=>style.getPropertyValue('--dq-'+key).trim()
  const axis={axisLabel:{fontSize:14,fontWeight:500,color:token('axis'),hideOverlap:true},
    splitLine:{lineStyle:{type:'dashed',color:token('grid')}}}
  const theme={
    color:[1,2,3,5,6,4,7,8,9,10].map(n=>token('chart-'+n)),
    textStyle:{fontFamily:token('font-sans'),color:token('text-primary')},
    line:{lineStyle:{width:2},smooth:false,connectNulls:false},
    legend:{inactiveColor:token('text-disabled'),pageTextStyle:{color:token('text-secondary')},pageIconColor:token('text-link'),textStyle:{fontSize:15,fontWeight:500,color:token('text-secondary')}},
    categoryAxis:axis,valueAxis:axis,timeAxis:axis,
    tooltip:{confine:true,backgroundColor:token('tooltip'),borderColor:token('border-strong'),
      textStyle:{fontSize:14,color:token('text-primary')}},
    axisPointer:{label:{color:token('text-primary'),backgroundColor:token('bg-nav-active')},lineStyle:{color:token('chart-crosshair'),type:'dashed'}},
    candlestick:{itemStyle:{color:token('market-up'),color0:token('market-down'),
      borderColor:token('market-up'),borderColor0:token('market-down')}}
  }
  return theme
}

// Named colours live outside ECharts' rotating series palette.
export function chartInk(){
  const style=getComputedStyle(document.documentElement)
  const get=(key:string)=>style.getPropertyValue('--dq-'+key).trim()
  return {
    strategy:get('chart-1'), benchmark:get('chart-2'), alternative:get('chart-3'), drawdown:get('chart-4'),
    grid:get('grid'),axis:get('axis'),zero:get('chart-zero'),volume:get('chart-volume'),
    positive:get('profit-positive'),negative:get('profit-negative'),warning:get('warning'),
    netTag:get('chart-return-tag'),referenceTag:get('chart-benchmark-tag'),riskTag:get('chart-risk-tag')
  }
}
