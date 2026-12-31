<script setup lang="ts">
import {onMounted,ref} from 'vue'
import type {Api} from './research'
import {useMarket} from './marketContext'
import BrowseGrid from './BrowseGrid.vue'

type Archive={revision:string;provider:string;imported:string;first:string;last:string;symbols:number;rows:number;default:string}
type Ledger={start:string;end:string;trades:number;fees:number;initial:number;final:number;net:number;mae:number;fills:Record<string,any>[]}
type Study={symbol:string;id:string;revision:string;market:string;samples:number;missing:number;train_start:string;train_end:string;lot:number;backtest:Ledger;replay:Ledger}
const props=defineProps<{api:Api;editable:boolean}>()
const market=useMarket()
const edition=ref<Archive>(),result=ref<Study>(),symbol=ref(''),busy=ref(false),note=ref('')
const through=ref('')
const names:Record<string,string>={ellendan_cn:'ellendan · MIT',hk_daily_v1:'eren2222 · Apache 2.0',market_history:'Market History · 仅本人研究'}
const money=(v:number)=>v.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:4})
const percent=(v:number)=>(100*v).toFixed(3)+'%'
const columns={signal:'信号日',fill:'模拟成交日',side:'方向',quantity:'股数',price:'收盘价',fee:'费用',cash:'结余'}
onMounted(async()=>{
 try{
  const d=await props.api<{archive?:Archive;result?:Study;note?:string}>('center/daily-study')
  edition.value=d.archive
  through.value=d.archive?.last||''
  result.value=d.result
  symbol.value=d.result?.symbol||d.archive?.default||''
  note.value=d.note||''
 }catch(e){note.value=(e as Error).message}
})
async function run(){
 if(!edition.value||busy.value)return
 busy.value=true;note.value=''
 try{
  const next=await props.api<Study>('center/daily-study',{method:'POST',body:JSON.stringify({revision:edition.value.revision,symbol:symbol.value.trim().toUpperCase(),through:through.value})})
  if(next.revision!==edition.value.revision||next.market!==market.code)throw Error('归档或市场已变更，请重新加载')
  result.value=next
 }catch(e){note.value=(e as Error).message}
 finally{busy.value=false}
}
</script>
<template>
<details v-if="edition" class="daily-study">
 <summary>{{market.label}}日线研究归档　{{edition.symbols.toLocaleString()}} 个代码 · {{edition.rows.toLocaleString()}} 条 · {{edition.first}} 至 {{edition.last}}　<span>模型训练、回测与模拟回放</span></summary>
 <div class="row"><strong>{{names[edition.provider]}}</strong><span :title="edition.revision">版本 {{edition.revision.slice(0,12)}}</span>
 <a class="link" :href="'#/prices?tab=history&snapshot=daily-'+edition.revision+'&symbol='+encodeURIComponent(symbol.toUpperCase())">查看归档日线</a></div>
 <p>仅用本版历史量价，按时间划分训练集、20 日回测和 20 日模拟回放。缺失交易日不补值。未核验公司行动、历史成分及当日接收时间，不计分红，不用于前瞻交易。</p>
 <p v-if="market.code==='HK'">可选 01299、01810、02388、03690。按港交所 2026-12-31 手数模拟，原有腾讯行情订阅授权单独核验。</p>
 <p v-if="market.code==='US'">可选 AAPL、MSFT、IBM、AMZN、SPY、NVDA、ADBE、TSLA、F、AIG、WM、COST、ORCL、BAC。与其他来源的收盘价可能有差异，按本版单独计算。</p>
 <form class="row" @submit.prevent="run">
  <label>证券代码 <input aria-label="研究归档证券代码" v-model.trim="symbol" required maxlength="12" :disabled="busy"></label>
  <label>截止日期 <input aria-label="研究归档截止日期" type="date" v-model="through" required :min="edition.first" :max="edition.last" :disabled="busy"></label>
  <button v-if="editable" type="submit" :disabled="busy">{{busy?'正在核验并训练…':'训练并运行历史模拟'}}</button>
  <small>岭回归 · 每次一手 · 次日收盘模拟成交 · 单边费用假设 0.1% · 期末清仓 · 不改动账户</small>
 </form>
 <p v-if="note" role="alert">{{note}}</p>
 <section v-if="result" class="daily-result">
  <strong>最近完成　{{result.symbol}} · {{result.samples.toLocaleString()}} 个训练样本 · {{result.train_start}} 至 {{result.train_end}} · 缺失 {{result.missing}} 日 · 每手 {{result.lot}} 股</strong>
  <div class="scroll"><table>
   <thead><tr><th>阶段</th><th>成交区间</th><th>预测平均绝对误差</th><th>成交笔数</th><th>模拟本金（{{market.currency}}）</th><th>费用</th><th>期末资金</th><th>净收益率</th></tr></thead>
   <tbody><tr v-for="(leg,i) in [result.backtest,result.replay]" :key="i">
    <td>{{i?'模拟回放':'样本外回测'}}</td><td>{{leg.start}} 至 {{leg.end}}</td><td>{{percent(leg.mae)}}</td><td>{{leg.trades}}</td><td>{{money(leg.initial)}}</td>
    <td>{{money(leg.fees)}}</td><td>{{money(leg.final)}}</td><td>{{percent(leg.net)}}</td></tr></tbody>
  </table></div>
  <details><summary>模拟成交明细 · {{result.id.slice(0,12)}}</summary>
   <BrowseGrid v-if="result.replay.fills.length" :fields="columns" :rows="result.replay.fills.map(f=>({...f,side:f.side==='buy'?'买入':'卖出'}))" compact/>
   <p v-else>本期无成交，未生成委托。</p>
  </details>
 </section>
</details>
<p v-else-if="note" role="alert">日线研究归档 · {{note}}</p>
</template>
<style scoped>
.daily-study{min-width:0;max-width:100%;background:#061e39;border:1px solid #245184;border-radius:6px;padding:9px 14px;color:#bed4ec;font-size:14px}
summary{color:#e6f2ff;cursor:pointer;line-height:24px}
summary span,.link{color:#65beff}
.daily-study :is(.row,p,.daily-result,.scroll){margin:10px 0}
.daily-study input{width:120px}
.daily-study input[type=date]{width:155px}
[role=alert]{color:#ffc888}
.scroll{overflow-x:auto}
.scroll :is(td,th){white-space:nowrap}
</style>
