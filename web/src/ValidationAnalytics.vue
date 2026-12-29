<script setup lang="ts">
import {computed, ref, watch} from 'vue'
import {decimal, pct, money} from './research'
import {labels, progress, short, status, usd, points, type Observation, type Snapshot} from './validationKpi'
import Grid from './ProfitTable.vue'
import Chart from './ValidationChart.vue'
const props=defineProps<{snapshot:Snapshot;empty:string}>()
defineEmits<{open:[key:string];focus:[observation:Observation]}>()
const d=computed(()=>props.snapshot.detail), m=computed(()=>d.value.metrics), obj=computed(()=>props.snapshot.selected)
const mode=ref<'nav'|'return'|'excess'>('nav')
watch(()=>d.value.benchmark,v=>{if(!v&&mode.value==='excess')mode.value='nav'})
const stages=computed(()=>{
  const s=props.snapshot.summary.stages
  return [...new Set(['RESEARCH_ONLY','BACKTEST_APPROVED','SHADOW_APPROVED','AWAITING_APPROVAL',
    'LIMITED_PAPER','PAPER_APPROVED','REJECTED','SUSPENDED',...Object.keys(s)])]
    .map(key=>({name:labels[key]||key,value:s[key]||0}))
})
const registry=computed(()=>props.snapshot.objects.filter(o=>o.env==='forward'))
const books=computed(()=>props.snapshot.objects.filter(o=>o.env==='observe'))
const forward=computed(()=>registry.value.filter(o=>o.required))
const rolling=computed(()=>[20,60,120,250].map(n=>{
  const r=d.value.rolling[n]
  return [n+' 日',pct(r?.net,true),pct(r?.excess,true),pct(r?.drawdown),decimal(r?.sharpe,2),pct(r?.win_rate),
    r?.trades,usd(r?.cost),r?'已核算':obj.value?.sealed?'封存中':d.value.error?'证据异常':'样本不足']
}))
const events=computed(()=>books.value.flatMap(o=>(o.events||[]).map(e=>[o.name,e.day,labels[e.event]||e.event,short(e.version),
  points(e.comparison?.gain),pct(e.comparison?.interval?.low),pct(e.comparison?.baseline_drawdown),pct(e.comparison?.drawdown),e.reason])).reverse())
const matrix=computed(()=>d.value.correlation)
const regimeRows=computed(()=>Object.entries(d.value.regimes||{}).map(([k,v])=>[k,v.days,pct(v.net,true)]))
const sensitivity=computed(()=>d.value.sensitivity?.map(v=>[v.name,pct(v.net,true),pct(v.excess,true),pct(v.drawdown)])||[])
</script>
<template>
  <div class="kpi-pair">
    <section class="card">
      <div class="top"><h2>策略与基准</h2>
        <select aria-label="图表口径" v-model="mode">
          <option value="nav">归一化净值</option><option value="return">累计收益率</option>
          <option v-if="d.benchmark" value="excess">超额收益率</option>
        </select>
      </div>
      <Chart v-if="d.curve.length" :detail="d" :kind="mode" title="策略与基准对比曲线"/>
      <div v-else class="chart-empty">{{empty}} · 需有同一版本的连续净值</div>
      <small>以窗口初始净值 1 为基准，拖动底部滑块缩放。曲线均按交易成本后的收益计算。</small>
    </section>
    <section class="card">
      <div class="top"><h2>回撤与风险</h2><button class="plain" @click="$emit('open','risk')">风险明细</button></div>
      <Chart v-if="d.curve.length" :detail="d" kind="drawdown" title="窗口回撤及风险线"/>
      <div v-else class="chart-empty">{{empty}} · 回撤待核验</div>
      <small>当前 {{pct(m.current_dd)}}　最大 {{pct(m.drawdown)}}　年化波动 {{pct(m.volatility)}}</small>
    </section>
  </div>
  <div class="kpi-pair equal">
    <section class="card">
      <div class="top"><h2>独立验证阶段分布</h2><small>登记对象 {{registry.length}}</small></div>
      <div v-if="registry.length" class="stage-bars">
        <div v-for="s in stages" :key="s.name"><span>{{s.name}}</span><meter min="0" :max="registry.length" :value="s.value"/><b>{{s.value}}</b></div>
      </div>
      <p v-else class="muted">尚未登记独立验证对象。</p>
      <small>同一对象只计当前阶段。研究版本、模型登记和模拟账户分别统计。</small>
      <details class="drilldown">
        <summary>研究效率与未通过原因</summary>
        <p>研究累计耗时 {{decimal(snapshot.summary.oos.elapsed/3600,2)}} 小时 · 通过 {{snapshot.summary.oos.passed}} / {{snapshot.summary.oos.total}} 个版本</p>
        <Grid :headers="['未通过原因','涉及版本数']" :rows="snapshot.summary.oos.failures"/>
      </details>
    </section>
    <section class="card">
      <div class="top"><h2>盈利与成本归因 · USD</h2><button class="plain" @click="$emit('open','net')">费用明细</button></div>
      <Chart v-if="m.gross!=null" :detail="d" kind="cost" title="交易及运营成本瀑布图"/>
      <div v-else class="chart-empty">{{empty}} · 暂无完整成本明细</div>
      <small>交易成本 {{usd(m.cost)}}　侵蚀率 {{pct(m.erosion)}}　{{m.operating==null?'运营费待核验':'运营费 '+money(m.operating)}}</small>
    </section>
  </div>
  <section class="card">
    <div class="top"><h2>多周期滚动复评</h2><small>同版本 · 截至 {{obj?.day||'—'}} · 已扣交易成本</small></div>
    <Grid :headers="['窗口','净收益率','超额收益','最大回撤','Sharpe','胜率','成交笔数','交易成本','状态']" :rows="rolling"/>
    <details v-if="regimeRows.length||sensitivity.length||matrix" class="drilldown">
      <summary>市场环境、稳健性与策略相关性</summary>
      <div class="kpi-pair equal">
        <div v-if="regimeRows.length"><h3>所选窗口分环境统计</h3><Grid :headers="['市场环境','区间数','复合收益']" :rows="regimeRows"/></div>
        <div v-if="sensitivity.length"><h3>历史验证段压力测试 · 对照买入持有</h3>
          <Grid :headers="['情景','净收益','超额收益','最大回撤']" :rows="sensitivity"/>
          <p>历史模拟相对验证段的收益差 {{points(d.decay)}}，两段时长可能不同。</p></div>
      </div>
      <p v-if="d.delta">进化候选相对{{d.comparator}}的全段变化　净收益 {{points(d.delta.net_return)}}　最大回撤 {{points(d.delta.max_drawdown)}}　换手率 {{points(d.delta.turnover)}}</p>
      <template v-if="matrix">
        <h3>同期日收益相关性</h3>
        <small>蓝色表示正相关，琥珀色表示负相关。排除波动为零的序列。</small>
        <div class="scroll" tabindex="0"><table><thead><tr><th>策略</th><th v-for="key in matrix.keys" :key="key">{{d.benchmarks?.[key]}}</th></tr></thead>
          <tbody><tr v-for="(line,i) of matrix.values" :key="matrix.keys[i]"><td>{{d.benchmarks?.[matrix.keys[i]]}}</td>
            <td v-for="(v,j) in line" :key="j" :style="{backgroundColor:'rgba('+(v>=0?'39,137,249':'214,132,36')+','+Math.abs(v)*.55+')'}">{{decimal(v,2)}}</td>
          </tr></tbody>
        </table></div>
      </template>
    </details>
  </section>
  <div class="kpi-pair equal">
    <section class="card">
      <div class="top"><h2>独立长期前瞻</h2><a class="link" href="#/shadow">影子观察</a></div>
      <p>第 {{snapshot.rules.milestones.join('、')}} 个合格交易日核查，终检前仅展示进度。</p>
      <p v-if="!forward.length" class="muted">尚无预登记的前瞻窗口。</p>
      <div class="progress-list">
        <button v-for="o in forward" class="track" :key="o.id" @click="$emit('focus',o)">
          <span>{{o.name}} · {{status(o)}}　{{progress(o)}}</span>
          <progress :value="o.sessions" :max="o.required"/>
          <small>{{o.pending?'距下次核查 '+(o.pending-o.sessions)+' 日':o.sealed?'等待独立终检':'终检已公开'}} · 剩余 {{Math.max(0,o.required!-o.sessions)}} 日 · 有效周期 {{o.periods??'待终检'}} / {{snapshot.rules.periods}}</small>
        </button>
      </div>
    </section>
    <section class="card">
      <div class="top"><h2>候选版本与在用版本</h2><a class="link" href="#/portfolio">连续组合与进化</a></div>
      <p>配对目标 {{snapshot.rules.pair_days}} 个前瞻交易日 · 最低改善 {{points(snapshot.rules.minimum_gain)}}。历史演练不计入。</p>
      <p v-if="!books.length" class="muted">尚无连续前瞻观察组合。</p>
      <div class="progress-list">
        <button class="track" v-for="o in books" :key="o.id" @click="$emit('focus',o)">
          <span>{{short(o.version)}} → {{short(o.candidate)}}　{{o.candidate?o.pair_days+' / '+snapshot.rules.pair_days:'暂无配对'}}</span>
          <progress v-if="o.candidate" :value="o.pair_days" :max="snapshot.rules.pair_days"/>
          <small>{{labels[o.comparison||'']||status(o)}} · 回退版本 {{short(o.backup)}} · 连续失败 {{o.failures}} 次</small>
        </button>
      </div>
    </section>
  </div>
  <section v-if="events.length" class="card"><h2>版本复评与回退记录</h2>
    <Grid :headers="['组合','日期','事件','版本','扣费改善','超额下界','在用回撤','候选回撤','依据']" :rows="events"/>
  </section>
</template>
