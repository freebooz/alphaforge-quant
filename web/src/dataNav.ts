import {ref,inject} from 'vue'
export const sections:Record<string,Record<string,string>>={
 'data-center':{kpi:'实时 KPI',history:'数据覆盖情况',uses:'数据质量与业务准入',volume:'最新入库',issues:'异常与修复'},
 browser:{all:'全部数据集',quotes:'行情数据',finance:'财务数据',macro:'宏观经济数据',index:'指数与成分数据',actions:'公司行动',recent:'最近浏览',stars:'我的收藏'},
 market:{all:'证券全景列表',us:'美股',cn:'A 股',etf:'ETF',index:'指数',delisted:'退市证券',pool:'历史股票池'},
 prices:{live:'实时行情',history:'历史行情',chart:'K 线分析',compare:'多证券对比',actions:'分红与拆股',events:'停复牌与公司事件'},
 sources:{providers:'数据源管理',tasks:'采集任务',parts:'实时入库记录',backfill:'历史数据补采',quota:'额度与授权'},
 quality:{score:'质量评分',checks:'完整性检查',gaps:'缺失数据',issues:'异常数据',diff:'跨来源差异',repair:'修复记录',uses:'业务准入'},
 snapshots:{list:'数据快照',detail:'快照明细',compare:'版本对比',asof:'历史时点查询',lineage:'数据血缘与影响分析'}
}
// Only abbreviate tab labels. The content heading uses the full section name.
const tabNames:Record<string,string>={
 '实时 KPI':'实时指标','数据覆盖情况':'数据覆盖','数据质量与业务准入':'业务准入','异常与修复':'异常修复',
 '全部数据集':'全部数据','宏观经济数据':'宏观经济','指数与成分数据':'指数成分',
 '证券全景列表':'证券全景','美股':'美股市场','A 股':'A股市场','ETF':'ETF','指数':'市场指数',
 'K 线分析':'K线分析','多证券对比':'证券对比','分红与拆股':'分红拆股','停复牌与公司事件':'公司事件',
 '数据源管理':'数据来源','实时入库记录':'入库记录','历史数据补采':'历史补采','额度与授权':'额度授权',
 '跨来源差异':'来源差异','历史时点查询':'时点查询','数据血缘与影响分析':'数据血缘'
}
export const tabName=(title:string)=>tabNames[title]??title
export const params=()=>new URLSearchParams(location.hash.split('?')[1]||'')
export function dataLink(page:string,tab:string,other:Record<string,string>={}){
 return '#/'+page+'?'+new URLSearchParams({tab,...other})
}
export function saveQuery(values:Record<string,string>){
 const p=params()
 for(const [k,v] of Object.entries(values)) v?p.set(k,v):p.delete(k)
 history.replaceState(history.state,'',location.hash.split('?')[0]+'?'+p)
 currentQuery.value=location.hash
}
export const currentQuery=ref(location.hash)
export function issueText(v?:string){
 return /KeyError/i.test(v||'')?'来源缺少预期字段，相关数据未更新。请核对来源字段和映射，修正后重试。':v||''
}
const aliases:Record<string,string>={yingweida:'NVDA',ywd:'NVDA',weiruan:'MSFT',pingguo:'AAPL',tesila:'TSLA',tsl:'TSLA',guizhoumaotai:'600519.SH',gzmt:'600519.SH',pinganyinhang:'000001.SZ',payh:'000001.SZ',guge:'GOOGL',yamaxun:'AMZN',facebook:'META',迪士尼:'DIS',沃尔玛:'WMT',摩根大通:'JPM',宁德时代:'300750.SZ',比亚迪:'002594.SZ',苹果:'AAPL',苹果公司:'AAPL',辉达:'NVDA',英伟达公司:'NVDA',茅台:'600519.SH',谷歌公司:'GOOGL',脸书:'META',美光:'MU',超微:'AMD',博通:'AVGO',台积电:'TSM',阿里巴巴:'BABA',微软:'MSFT',英伟达:'NVDA',特斯拉:'TSLA',亚马逊:'AMZN',谷歌:'GOOGL',贵州茅台:'600519.SH',平安银行:'000001.SZ',甲骨文:'ORCL',美国银行:'BAC',可口可乐:'KO',英特尔:'INTC',奈飞:'NFLX'}
export const codeFor=(s:string)=>Object.hasOwn(aliases,s.trim())?aliases[s.trim()]:s.trim()
export const quoteLink=(symbol:string,snapshot='archive')=>dataLink('prices','history',{symbol,snapshot})
type Visit={label:string;link:string}
export function library(scope:string){
 const key='afq.data.'+inject('storageScope',()=> '')()+scope
 function read(k:string):Visit[]{
   try{const list=JSON.parse(localStorage.getItem(key+k)||'[]')
     return list.filter((v:Visit)=>typeof v.label==='string'&&/^#\/(browser|prices|market|snapshots)\?/.test(v.link)).slice(0,100)
   }catch{return []}
 }
 const stars=ref(read('.stars')),recent=ref(read('.recent')),warning=ref('')
 function store(k:string,arr:Visit[]){try{localStorage.setItem(key+k,JSON.stringify(arr))}catch{warning.value='浏览器存储不可用，本次变更仅当前页有效'}}
 function star(v:Visit){
   stars.value=stars.value.some(i=>i.link===v.link)?stars.value.filter(i=>i.link!==v.link):[v,...stars.value].slice(0,100)
   store('.stars',stars.value)
 }
 function visit(v:Visit){recent.value=[v,...recent.value.filter(i=>i.link!==v.link)].slice(0,30); store('.recent',recent.value)}
 return {stars,recent,warning,star,visit,clear:()=>{recent.value=[];store('.recent',[])}}
}
