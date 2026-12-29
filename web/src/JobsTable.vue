<script setup lang="ts">
import { useNumber } from "./display"
const numberOf = useNumber()
import {states,when,type Job} from './research'
defineProps<{jobs:Job[];rid?:string;editable?:boolean}>()
defineEmits<{open:[id:string];control:[id:string,action:string]}>()
</script>
<template><div class="scroll" v-if="jobs.length">
<table><thead><tr><th>实验 / 任务</th><th>创建时间</th><th>状态</th><th>任务说明</th><th>操作</th></tr></thead>
<tbody><tr v-for="j in jobs" :key="j.id" :class="{chosen:j.run_id&&j.run_id===rid}">
<td><span tabindex="0" :title="j.run_id?'任务 '+j.id+' · 实验 '+j.run_id:'任务 '+j.id" class="record-no">{{numberOf(j.id,j.created_at)}}</span></td>
<td>{{when(j.created_at)}}</td><td :class="{minus:j.state==='failed',plus:j.state==='done'}">{{states[j.state]||j.state}}</td>
<td><span class="truncate" tabindex="0" :title="j.note">{{j.note}}</span></td>
<td><button v-if="j.run_id&&j.state==='done'" class="link" @click="$emit('open',j.run_id)">查看 ›</button>
<button v-else-if="editable&&['queued','running'].includes(j.state)" class="link" @click="$emit('control',j.id,'pause')">暂停训练</button>
<button v-else-if="editable&&['failed','paused'].includes(j.state)" class="link" @click="$emit('control',j.id,'continue')">恢复训练</button>
<span v-else>—</span></td></tr></tbody></table>
</div><p v-else>尚无实验记录。</p></template>
