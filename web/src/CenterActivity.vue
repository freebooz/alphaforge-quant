<script setup lang="ts">
import {computed} from 'vue'
import {clock,members,primary,summary,units,useActivity} from './workspaceActivity'
import {attention,destinations,tradeNames} from './runtime'
import {when} from './research'
import Icon from './Icon.vue'

import {issueText} from './dataNav'
const props=defineProps<{icon:string;readOnly?:boolean}>()
const {snapshot:s,status,connect}=useActivity()
const rows=computed(()=>members(s.value,props.icon))
const lead=computed(()=>primary(rows.value))
const events=computed(()=>s.value?.activity.filter(e=>!units[props.icon]||units[props.icon].includes(e.key)).slice(0,8)??[])
const stale=computed(()=>status.value!=='已连接')
const worker=computed(()=>{
 const r=s.value?.resources
 if(!r?.time)return '未收到工作进程心跳'
 return (Date.parse(s.value!.observed)-r.time*1000>180000?'心跳过期 ':'工作进程心跳 ')+clock(r.time*1000)
})
const note=computed(()=>{
 const d=s.value,c=lead.value
 if(!d||!c)return ''
 if(props.icon==='grid')return events.value[0]?.note||'暂无任务记录'
 if(props.icon==='wallet')return tradeNames[d.trading.mode]+' · '+(d.trading.accounts.length?c.note:'尚未创建模拟账户')
 if(c.note)return c.note
 if(props.icon==='data')return '等待采集任务'
 if(props.icon==='model')return '暂无因子研究或训练任务'
 if(props.icon==='chart')return '暂无策略研究、回测或验证任务'
 return d.scheduler?'最近调度 '+when(d.scheduler):'自主调度器未上报心跳'
})
const labels:Record<string,string>={ok:'已完成',done:'已完成',queued:'排队',running:'运行中',failed:'失败',cancelled:'已取消',
 pending:'待处理',paused:'暂停',quarantine:'隔离',locked:'授权受限',retry:'待重试',quota:'等待额度',resource:'等待资源',
 'trade-off':'交易已锁定','trade-enable':'启用模拟交易','global-freeze':'冻结','runtime-start':'启动','runtime-pause':'暂停','runtime-resume':'恢复'}
</script>
<template>
<section class="center-activity" aria-label="运行动态" :class="{stale}">
 <details>
  <summary>
   <span class="ca-title"><Icon name="signal"/>运行动态</span>
   <span class="ca-state" :class="{warn:stale||lead&&attention(lead)}">{{stale?(s?'数据已过期':status):lead?.state}}</span>
   <span v-if="s" class="ca-count">{{summary(s,icon)}}</span>
   <span class="ca-note" :title="issueText(note)">{{s?issueText(note):'正在等待服务端运行快照'}}</span>
   <span v-if="s" class="ca-heart" :title="'服务采样 '+when(s.observed)">{{worker}}</span>
   <span class="ca-toggle">明细 <Icon name="right"/></span>
  </summary>
  <div class="ca-content" v-if="s">
   <div>
    <div class="ca-heading">任务与资源<span>{{stale?'最后采样':'服务采样'}} {{when(s.observed)}}</span></div>
    <div class="ca-resource">系统 CPU {{s.resources.cpu_utilization==null?'—':(s.resources.cpu_utilization*100).toFixed(1)+'%'}}　进程内存 {{s.resources.memory_mb==null?'—':s.resources.memory_mb+' MiB'}}</div>
    <a v-for="c in rows" :key="c.key" class="ca-row" :href="'#/'+destinations[c.key]">
     <strong>{{c.name}}</strong><span :class="{warn:attention(c)}">{{c.state}}</span>
     <span>{{c.key==='simulation'?'监控':'运行'}} {{c.running}} · 排队 {{c.waiting}} <template v-if="c.progress!=null">· {{c.progress}}%</template></span>
     <small>{{c.task||'暂无任务'}} {{issueText(c.note)}} {{c.stamp?when(c.stamp):''}}</small>
    </a>
   </div>
   <div>
    <div class="ca-heading">最近动态<span>本地时间</span></div>
    <div class="ca-row" v-for="(e,i) in events" :key="i">
      <time>{{when(e.at)}}</time><strong>{{e.name}}</strong><span>{{labels[e.state]||e.state}}</span>
      <small v-if="e.note">{{issueText(e.note)}}</small>
    </div>
    <p v-if="!events.length">该中心暂无运行记录。任务状态变化后会在这里显示。</p>
   </div>
  </div>
 </details>
 <div v-if="status==='重连中'" class="ca-warning" role="status">运行推送已中断，正在重连。<button v-if="!props.readOnly" class="plain" type="button" @click="connect">立即重连</button></div>
</section>
</template>
<style scoped>
.center-activity{color:var(--dq-text-secondary);background:var(--dq-bg-card);margin:0 var(--gutter) var(--gap);border:0;border-radius:var(--dq-radius-md);font-size:var(--dq-small);font-variant-numeric:tabular-nums}
.center-activity summary{display:flex;align-items:center;gap:14px;padding:5px var(--dq-card-padding);cursor:pointer;list-style:none;min-height:32px}
.center-activity summary::-webkit-details-marker{display:none}
.center-activity summary:hover,.ca-row:is(a):hover{background:var(--dq-bg-table-hover)}
.ca-title,.ca-toggle,.ca-heading,.ca-warning{display:flex;align-items:center;gap:6px}
.ca-title,.ca-toggle,.ca-row strong{color:var(--dq-text-link)}
.ca-title,.ca-heading{font-weight:600}
.ca-state{color:var(--dq-success)}
.ca-state:before{content:'';display:inline-block;width:7px;height:7px;background:currentColor;border-radius:50%;margin-right:6px}
.ca-note{white-space:nowrap;text-overflow:ellipsis;overflow:hidden;flex:1;min-width:50px}
.ca-heart,.ca-row time,.ca-heading span,.ca-row small{color:var(--dq-text-tertiary)}
.ca-heading span{font-weight:400}
.ca-title .icon,.ca-toggle .icon{width:16px;height:16px}
details[open] .ca-toggle .icon{transform:rotate(90deg)}
.ca-content{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px;padding:10px 16px}
.ca-row,.ca-heading{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 10px;padding:8px 0;overflow-wrap:anywhere}
.ca-row{border-top:1px solid var(--dq-border-card);color:inherit;text-decoration:none}
.ca-row small{flex-basis:100%;font-size:inherit}
.ca-resource,.ca-warning{padding:6px 12px;background:var(--dq-primary-subtle)}
.center-activity .warn,.ca-warning{color:var(--dq-warning)}
@media(max-width:1000px){
 .center-activity summary{display:grid;grid-template-columns:auto auto 1fr auto;gap:6px 12px}
 .ca-note{grid-column:1/4;grid-row:2}
 .ca-heart{grid-column:4;grid-row:2;justify-self:end}
 .ca-toggle{grid-row:1;grid-column:4;justify-self:end}
}
@media(max-width:730px){
 .ca-content{grid-template-columns:minmax(0,1fr);gap:12px}
 .center-activity summary{grid-template-columns:auto 1fr auto;padding:8px 10px;gap:4px 8px}
 .ca-toggle{grid-column:3}
 .ca-count{grid-column:1/4;grid-row:2}
 .ca-note,.ca-heart{display:none}
 details[open] .ca-note,details[open] .ca-heart,.warn~.ca-note{display:block;grid-column:1/4;grid-row:auto;justify-self:start;white-space:normal;overflow-wrap:anywhere}
}
</style>
