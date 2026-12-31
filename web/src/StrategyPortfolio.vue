<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed,ref,watch} from 'vue'
import {pct,money} from './research'

export type StrategyRisk = {volatility:number,beta:number,stress:number,factor:number,risk_share:number[],symbols:string[],correlation:(number|null)[][]}
export type Diagnostics = {spy_excess:number,beta:number|null,alpha:number|null,information_ratio:number|null,positive_months:number,monitoring:Record<string,{net:number,excess:number,drawdown:number,sharpe:number|null}>}
export type Opportunity = {mature:string|null,status:string,hypothetical:number|null,delayed:number|null,receipts:string[]}
type SimExecution = {execution_id:string,signal:string,order_id:string,day:string,symbol:string,quantity:number,reference:number,price:number,fee:number,slippage:number,impact:number,cost:number,realized:number,held:number}
export type Simulation = {states:Record<string,number>,reasons:Record<string,number>,status:string,status_reason:string,submitted:number,days:number,fills:number,net:number,drawdown:number,cost_cents:number,pending:number,executions?:SimExecution[],daily_nav?:number[]}
export type Cohorts = Record<string,{samples:number,positive:number,gross:number}>
type Row = {symbol:string,sector:string,held:number,target:number,current_weight?:number,target_weight?:number,quantity:number,expected_cost?:number}
const props=defineProps<{risk?:StrategyRisk|null,rows:Row[],curves?:Diagnostics,groups?:Cohorts,simulation?:Simulation,weights?:Record<string,number>,names:Record<string,string>}>()
const sectors=computed(()=>{
 const lines:Record<string,{current:number,goal:number}>={}
 for(const r of props.rows){
   const item=lines[r.sector]??={current:0,goal:0}
   item.current+=r.current_weight??0
   item.goal+=r.target_weight??0
 }
 return lines
})
const weightSum=computed(()=>Object.values(props.weights||{}).reduce((a,b)=>a+b,0))
const page=ref(0)
const fills=computed(()=>props.simulation?.executions??[])
const count=computed(()=>Math.ceil(fills.value.length/25))
watch(fills,()=>{page.value=0})
const tint=(r:number|null)=> r==null?'transparent':r>=.8?'rgba(224,112,73,.35)':r>0?'rgba(42,136,145,'+(.05+r*.30)+')':'rgba(117,127,157,.14)'
</script>
<template>
<section class="card">
 <h2>组合敞口与调仓</h2>
 <template v-if="risk">
 <div class="facts"><span>年化波动<b>{{pct(risk.volatility)}}</b></span><span>完全正相关压力<b>{{pct(risk.stress)}}</b></span><span>绝对 Beta 敞口<b>{{risk.beta.toFixed(3)}}</b></span><span>因子集中度<b>{{pct(risk.factor)}}</b></span></div>
 <p>行业组 · {{Object.entries(sectors).map(([name,v])=>name+' '+pct(v.current)+' → '+pct(v.goal)).join('　')}}</p>
 <p v-if="weights">开发期冻结的子策略预算 · {{Object.entries(weights).map(([name,v])=>names[name]+' '+pct(v/weightSum)).join('　')}}</p>
 <div class="scroll"><table><thead><tr><th>证券</th><th>行业组</th><th>当前仓位</th><th>目标仓位</th><th>净调整股数</th><th>方差贡献</th><th>估算往返费用 {{marketInfo.currency}}</th></tr></thead>
 <tbody><tr v-for="row in rows" :key="row.symbol"><td>{{row.symbol}}</td><td>{{row.sector}}</td><td class="af-number">{{pct(row.current_weight)}}</td><td class="af-number">{{pct(row.target_weight)}}</td><td>{{row.quantity}}</td><td class="af-number">{{pct(risk.risk_share[risk.symbols.indexOf(row.symbol)])}}</td><td>{{row.expected_cost?money(row.expected_cost/100):'—'}}</td></tr></tbody></table></div>
 <details><summary>60 日收益相关性热力图</summary>
 <div class="scroll"><table><thead><tr><th>证券</th><th v-for="s in risk.symbols" :key="s">{{s}}</th></tr></thead>
 <tbody><tr v-for="(line,i) in risk.correlation" :key="i"><td>{{risk.symbols[i]}}</td><td v-for="(r,j) in line" :key="j" :style="{backgroundColor:tint(r)}">{{r?.toFixed(2)??'缺失'}}</td></tr></tbody></table></div>
 <small>橙色表示相关系数达到 0.80。风险预算使用指数加权并向对角阵收缩的协方差。未知行业共享限额。</small></details>
 </template>
 <p v-else>该日缺少可核验的风险矩阵。</p>
</section>
<section v-if="curves" class="card">
 <h2>历史表现监测</h2>
 <p>相对 {{marketInfo.benchmark}} 超额 {{pct(curves.spy_excess,true)}} · 年化 Alpha {{pct(curves.alpha,true)}} · Beta {{curves.beta?.toFixed(2)??'—'}} · 信息比率 {{curves.information_ratio?.toFixed(2)??'—'}} · 盈利月份 {{pct(curves.positive_months)}}</p>
 <div class="scroll"><table><thead><tr><th>区间末尾交易日数</th><th>交易净收益</th><th>相对 {{marketInfo.benchmark}} 超额</th><th>最大回撤</th><th>年化夏普</th></tr></thead>
 <tbody><tr v-for="(row,n) in curves.monitoring" :key="n"><td>{{n}}</td><td class="af-number">{{pct(row.net,true)}}</td><td class="af-number">{{pct(row.excess,true)}}</td><td class="af-number">{{pct(row.drawdown)}}</td><td>{{row.sharpe?.toFixed(2)??'—'}}</td></tr></tbody></table></div>
 <small>{{marketInfo.benchmark}} 为含分红的市场参照，未扣买卖费用。监测止于所选历史区间末日。</small>
</section>
<section v-if="groups" class="card">
 <h2>机会复盘 · 反事实</h2>
 <p>按次日开盘至预测到期日收盘计算假设持有的毛收益。样本含重叠日期，不计入账户净值。</p>
 <div class="scroll"><table><thead><tr><th>处理结果</th><th>到期样本</th><th>假设毛收益均值</th><th>正收益比例</th></tr></thead>
 <tbody><tr v-for="(v,k) in groups" :key="k"><td>{{k}}</td><td>{{v.samples}}</td><td class="af-number">{{pct(v.gross,true)}}</td><td class="af-number">{{pct(v.positive)}}</td></tr></tbody></table></div>
</section>
<section v-if="simulation" class="card">
 <h2>模拟引擎交叉核验 · 历史回放</h2>
 <div class="facts"><span>意图数<b>{{simulation.submitted}}</b></span><span>接单 / 拒绝 / 跳过<b>{{simulation.states.ACCEPTED||0}} / {{simulation.states.RISK_REJECTED||0}} / {{simulation.states.SKIPPED||0}}</b></span><span>成交笔数<b>{{simulation.fills}}</b></span><span>模拟净收益<b>{{pct(simulation.net,true)}}</b></span><span>最大回撤<b>{{pct(simulation.drawdown)}}</b></span><span>交易成本 {{marketInfo.currency}}<b>{{money(simulation.cost_cents/100)}}</b></span></div>
 <p>{{simulation.days}} 个历史交易日 · 在途 {{simulation.pending}} 笔 · {{simulation.status_reason||simulation.status}}</p>
 <p>{{Object.entries(simulation.reasons).map(([k,v])=>k+' '+v+' 次').join(' · ')||'无跳过或拒绝记录'}}</p>
 <details v-if="fills.length">
 <summary>模拟成交明细 · {{fills.length}} 笔</summary>
 <p>金额单位为{{marketInfo.currency}}。含费用的成交净损益仅在卖出时确认。</p>
 <div class="scroll"><table><thead><tr><th>成交日</th><th>证券</th><th>买入 / 卖出股数</th><th>开盘价</th><th>成交价</th><th>手续费</th><th>滑点</th><th>冲击</th><th>交易成本</th><th>已实现损益</th><th>成交后持仓</th><th>决策标识</th><th>成交标识</th></tr></thead>
 <tbody><tr v-for="f in fills.slice(page*25,page*25+25)" :key="f.execution_id"><td>{{f.day}}</td><td>{{f.symbol}}</td><td>{{f.quantity}}</td><td class="af-number">{{money(f.reference/100)}}</td><td class="af-number">{{money(f.price/100)}}</td><td class="af-number">{{money(f.fee/100)}}</td><td class="af-number">{{money(f.slippage/100)}}</td><td class="af-number">{{money(f.impact/100)}}</td><td class="af-number">{{money(f.cost/100)}}</td><td>{{f.quantity<0?money(f.realized/100):'—'}}</td><td>{{f.held}}</td><td>{{f.signal||'账户保护'}}</td><td>{{f.execution_id}}</td></tr></tbody></table></div>
 <div v-if="count>1" class="row"><button type="button" :disabled="page===0" @click="page--">上一页</button><span>第 {{page+1}} / {{count}} 页</span><button type="button" :disabled="page+1>=count" @click="page++">下一页</button></div>
 </details>
 <small>使用冻结的历史意图，在独立模拟账户按开盘与收盘事件核算。成交容量、风险限制和实际持仓会影响执行，不计入未知市场前瞻天数。</small>
</section>
</template>
