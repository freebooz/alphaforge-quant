<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { type Api, type Report, pct, decimal, when } from "./research";
import Drawer from "./Drawer.vue";
type Projection = {
  symbol:string; id:string; price:number; as_of:string; expires_at:string;
  up:number; flat:number; down:number; return:number; excess:number; net:number;
  volatility:number; drawdown:number; lower:number; upper:number; rank:number;
  intercept:number; effects:{name:string; value:number; effect:number}[];
  actual:null|{exit:string; observed_return:number; error:number; drawdown:number;
    volatility:number; correct:boolean; covered:boolean; duration:number;event:number};
};
type Batch = {
  day:string; model:string; quality:string; environment:string; horizon:number; regime:string;
  snapshot:string; rows:Projection[]; coverage:number; band_bp:number; alpha:number; history:number|null;
  calibration:{sufficient:boolean; temperature:number; count:number};
  metrics:{count:number; brier:number; ece:number; coverage:number; three_accuracy:number;
    ic:number|null; rank_ic:number|null; up_brier:number; prior_brier:number; confusion:number[][]};
};
const props=defineProps<{report:Report;api:Api}>();
const horizon=ref(5),day=ref(""),variant=ref("primary"),query=ref("");
const batch=ref<Batch>(),detail=ref<Projection>(),error=ref("");
const minimum=ref<number|string>(""),cap=ref<number|string>("");
const rows=computed(()=>batch.value?.rows.map((p,i)=>({...p,position:i+1})).filter(p=>
  p.symbol.includes(query.value.toUpperCase()) && (minimum.value==="" || p.return*100>=Number(minimum.value)) &&
  (cap.value==="" || p.drawdown*100<=Number(cap.value))));
const source:Record<string,string>={historical:"滚动回测","paper-replay":"历史模拟","archive-replay":"归档补录",shadow:"影子观察"};
let generation=0;
async function load(){
  const id=++generation;
  error.value="";batch.value=undefined;detail.value=undefined;
  try {
    const params=new URLSearchParams({variant:variant.value,horizon:String(horizon.value)});
    if(day.value)params.set("day",day.value);
    const result=await props.api<Batch>("models/"+props.report.run_id+"/forecasts?"+params);
    if(id===generation)batch.value=result;
  } catch(e) {
    if(id===generation)error.value=e instanceof Error?e.message:"预测读取失败";
  }
}
watch([horizon,day,variant],load,{immediate:true});
</script>
<template>
<section class="card" aria-label="逐股预测">
  <div class="top"><h2>逐股预测与到期反馈</h2><button class="plain" @click="load">刷新预测</button></div>
  <div class="row">
    <label>来源 <select v-model="variant"><option value="primary">滚动全量</option><option value="incremental">增量候选</option><option value="forward">入账后新增</option></select></label>
    <label>决策日 <input v-model="day" type="date"/></label><button v-if="day" class="link" @click="day=''">最近交易日</button>
    <label>周期 <select v-model="horizon"><option v-for="h in report.protocol.learning?.periods" :key="h" :value="h">{{h}} 日</option></select></label>
    <input v-model.trim="query" type="search" aria-label="筛选预测股票" placeholder="股票代码" size="10"/>
    <label>最低预期收益 % <input v-model.number="minimum" type="number" step="any"/></label>
    <label>最高回撤 % <input v-model.number="cap" type="number" min="0" max="100" step="any"/></label>
  </div>
  <p v-if="error" class="alert" role="alert">{{error}}</p>
  <p v-else-if="!batch" role="status">正在核验预测及快照…</p>
  <template v-else>
    <p>{{batch.day}} · {{source[batch.environment]||batch.environment}} · {{batch.model}} · {{batch.regime}} · {{batch.quality}} · 震荡范围 ±{{batch.band_bp}} 基点</p>
    <p>从下一交易日开盘计算 {{batch.horizon}} 日收益。按预测分位排序，区间由校准集绝对残差的 {{pct(batch.coverage)}} 分位数估计。点击代码查看收益贡献。</p>
    <div class="scroll" v-if="rows?.length">
      <table aria-label="多周期股票预测">
        <thead><tr><th>排名</th><th>代码</th><th>收盘 USD</th><th>上涨</th><th>震荡</th><th>下跌</th>
          <th>预期收益</th><th>超额</th><th>波动</th><th>最大回撤</th><th>区间下界</th><th>区间上界</th>
          <th>真实收益</th><th>实际减预测</th><th>行情截止</th><th>信号到期</th></tr></thead>
        <tbody><tr v-for="r in rows" :key="r.id">
          <td>{{r.position}}</td><td><button class="link" @click="detail=r">{{r.symbol}}</button></td><td>{{decimal(r.price,2)}}</td>
          <td>{{pct(r.up)}}</td><td>{{pct(r.flat)}}</td><td>{{pct(r.down)}}</td><td>{{pct(r.return,true)}}</td>
          <td>{{pct(r.excess,true)}}</td><td>{{pct(r.volatility)}}</td><td>{{pct(r.drawdown)}}</td>
          <td>{{pct(r.lower)}}</td><td>{{pct(r.upper)}}</td><td>{{r.actual?pct(r.actual.observed_return):"待到期"}}</td>
          <td>{{pct(r.actual?.error,true)}}</td><td>{{when(r.as_of)}}</td><td>{{when(r.expires_at)}}</td>
        </tr></tbody>
      </table>
    </div><p v-else>当日没有符合筛选条件的有效成分。</p>
    <p>校准样本 {{batch.calibration.count}} · {{batch.calibration.sufficient?'温度系数 '+decimal(batch.calibration.temperature):'类别或样本不足，保留原始概率'}} · Ridge 正则系数 {{batch.alpha}} · {{batch.history?batch.history+' 日滚动':'扩展训练窗口'}}</p>
    <p>主模型滚动样本外共 {{batch.metrics.count}} 条 · 三分类准确率 {{pct(batch.metrics.three_accuracy)}} · Brier {{decimal(batch.metrics.brier)}} · 上涨 ECE {{pct(batch.metrics.ece)}} · 实测覆盖率 {{pct(batch.metrics.coverage)}} · Rank IC {{decimal(batch.metrics.rank_ic)}}</p>
    <details><summary>主模型样本外混淆矩阵与基准</summary>
      <p>上涨 Brier {{decimal(batch.metrics.up_brier)}} · 训练期上涨频率基准 {{decimal(batch.metrics.prior_brier)}} · 收益 IC {{decimal(batch.metrics.ic)}}</p>
      <div class="scroll"><table><thead><tr><th>实际方向</th><th>预测下跌</th><th>预测震荡</th><th>预测上涨</th></tr></thead>
      <tbody><tr v-for="(row,i) in batch.metrics.confusion" :key="i"><td>{{['下跌','震荡','上涨'][i]}}</td><td v-for="(n,j) in row" :key="j">{{n}}</td></tr></tbody></table></div>
    </details>
    <Drawer v-if="detail" :title="detail.symbol+' · '+batch.horizon+' 日收益依据'" @close="detail=undefined">
      <p>快照 {{batch.snapshot}} · 预测编号 {{detail.id}}</p>
      <p>截距 {{pct(detail.intercept,true)}} 与所有特征贡献之和为 {{pct(detail.return,true)}}。贡献来自标准化后的 Ridge 回归，仅解释收益估计。</p>
      <p v-if="detail.actual">{{detail.actual.exit}} 到期 · 方向{{detail.actual.correct?'命中':'未命中'}} · {{detail.actual.covered?'区间内':'区间外'}} · 实际波动 {{pct(detail.actual.volatility)}} · 实际回撤 {{pct(detail.actual.drawdown)}} · 第 {{detail.actual.duration}} 日{{['先触止损','到期','先触止盈'][detail.actual.event+1]}}</p>
      <div class="scroll"><table aria-label="逐因子贡献"><thead><tr><th>因子</th><th>原始值</th><th>收益贡献</th></tr></thead>
      <tbody><tr v-for="item in detail.effects" :key="item.name"><td>{{item.name}}</td><td>{{decimal(item.value,6)}}</td><td>{{pct(item.effect,true)}}</td></tr></tbody></table></div>
    </Drawer>
  </template>
</section>
</template>
