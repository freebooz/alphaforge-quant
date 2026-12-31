<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed} from 'vue'
import {type Report,comparable,excess,costs,money,pct,pp,tone,limit,dollars,gates} from './research'
const props=defineProps<{report:Report;mode:"rules"|"profit"|"stress"}>()
const r=computed(()=>props.report)
const m=computed(()=>r.value.backtest.strategies.ensemble.metrics)
const stress=computed(()=>[m.value,r.value.stress['2'],r.value.stress['3']])
</script>
<template>
<template v-if="mode==='rules'">
<p class="notice">{{gates[r.gate.status]}} · {{r.gate.reason}}</p>
<h3>封存时的检查条件</h3>
<ol>
<li>账本复算一致。账本异常时隔离该实验。</li>
<li>相对同池等权的净超额为正，最大回撤低于 {{pct(limit(r))}}。</li>
<li>方向预测不能退化，须超过多数类基线。当前准确率 {{pct(r.diagnostics.hit_rate)}}，多数类基线 {{pct(r.diagnostics.majority_accuracy)}}。</li>
<li>超额收益 95% 区间下界须大于零。{{comparable(r.backtest)?'本次区间为 '+pp(r.interval.low)+' 至 '+pp(r.interval.high)+' 个百分点。':'本次等权未成交，无法比较。'}}</li>
<li>正式模拟准入需至少 252 个连续合格的前瞻交易日。报告生成时为 {{r.forward_days}} 日，独立历史模拟不计入。最新进度可在模拟账户查看。</li>
</ol>
<p>符合条件后仍需独立验证与人工审批。系统仅用于研究和模拟。</p>
</template>
<template v-else>
<template v-if="mode==='profit'">
<h3>扣除佣金和滑点后</h3>
<div class="facts"><span>回测净盈亏<b>{{dollars(m.final_usd-r.backtest.strategies.ensemble.nav[0])}}</b></span><span>期末净值<b>${{money(m.final_usd)}}</b></span><span>年化收益<b>{{pct(m.annual,true)}}</b></span><span>最大回撤<b class="minus">{{pct(m.max_drawdown)}}</b></span></div>
<p>以融合策略期末净值减期初净值计算净盈亏。分段使用上段末日净值作为下一段本金，回撤按段内峰值计算。历史模拟独立起算。</p>
<div v-if="comparable(r.backtest)">
<h3>相对同池等权</h3>
<p>总超额 {{pp(excess(r.backtest))}} 个百分点，95% 区间为 {{pp(r.interval.low)}} 至 {{pp(r.interval.high)}} 个百分点。{{r.interval.low<=0?'区间下界未超过零，尚不能确认稳定超额。':''}}</p></div>
<p v-else>等权组合未成交，无法核对超额收益。</p>
</template>
<h2>成本压力测试</h2>
<p>对同一滚动回测提高交易成本，比较各档净收益与回撤。</p>
<div class="scroll"><table><thead><tr><th>成本情景</th><th>佣金 ({{marketInfo.currency}})</th><th>滑点 ({{marketInfo.currency}})</th><th>合计 ({{marketInfo.currency}})</th><th>净收益</th><th>最大回撤</th></tr></thead>
<tbody><tr v-for="(s,i) in stress" :key="i"><td>{{['常规','双倍','三倍'][i]}}</td><td class="af-number">{{money(s.fee_usd)}}</td><td class="af-number">{{money(s.impact_usd)}}</td><td class="af-number">{{money(costs(s))}}</td><td :class="tone(s.net_return)">{{pct(s.net_return,true)}}</td><td class="af-number">{{pct(s.max_drawdown)}}</td></tr></tbody></table></div>
<p v-if="mode==='profit'">收益按期末收盘价计量，未扣强制清仓、税费与运营成本。回测结果无法保证未来收益。</p>
</template>
</template>
