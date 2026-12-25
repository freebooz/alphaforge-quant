<script setup lang="ts">
import {computed,ref} from 'vue'
import Brand from './Brand.vue'
import Icon from './Icon.vue'
import Drawer from './Drawer.vue'
import {groups,pages,roles,type Page,type Workbench} from './research'

const props=defineProps<{page:Page;bench:Workbench;wall:boolean;busy:boolean;login:boolean}>()
defineEmits<{logout:[];refresh:[];fullscreen:[];menu:[]}>()
const indexOpen=ref(false)
const index=computed(()=>pages.findIndex(([id])=>id===props.page))
const group=computed(()=>groups.find(g=>g.items.some(([id])=>id===props.page))!)
const jump=(offset:number)=>'#/'+pages[(index.value+offset+pages.length)%pages.length][0]
const nyDate=computed(()=>{
  // The bench is refreshed on a timer even when a page spans midnight.
  if(!props.bench)return ''
  return new Intl.DateTimeFormat('sv-SE',{timeZone:'America/New_York'}).format(new Date())
})
</script>
<template>
<header class="terminal-bar">
  <template v-if="page==='overview'">
    <Brand/>
    <h1>量化研究总览</h1>
  </template>
  <div v-else class="trail">
    <button class="nav-toggle" aria-label="展开导航" @click="$emit('menu')"><Icon name="panel"/></button>
    <span>{{group.label}}</span><Icon name="right"/><strong>{{pages[index][1]}}</strong>
  </div>
  <div class="tools">
    <a class="environment" v-if="page==='overview'" href="#/settings"><i/>仅模拟 · 实盘关闭</a>
    <template v-else>
      <span class="ny"><Icon name="calendar"/>纽约 {{nyDate}}</span>
      <a href="#/audit" class="role">{{roles[bench.role]}}</a>
    </template>
    <button class="op" title="刷新数据" aria-label="刷新数据" @click="$emit('refresh')" :disabled="busy">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 5v6h-6M4 19v-6h6M20 11A8 8 0 0 0 6 6m-2 7a8 8 0 0 0 14 5"/></svg>
    </button>
    <button class="op" title="全部页面" aria-label="全部页面" @click="indexOpen=true"><Icon name="grid"/></button>
    <a class="op step-page" title="上一页" aria-label="上一页" :href="jump(-1)"><Icon name="left"/></a>
    <a class="op step-page" title="下一页" aria-label="下一页" :href="jump(1)"><Icon name="right"/></a>
    <button class="op" :title="wall?'退出全屏':'全屏展示'" :aria-label="wall?'退出全屏':'全屏展示'" @click="$emit('fullscreen')"><Icon :name="wall?'exit':'full'"/></button>
    <button v-if="login" class="plain" :disabled="busy" @click="$emit('logout')">退出</button>
  </div>
</header>
<Drawer v-if="indexOpen" title="全部页面" @close="indexOpen=false">
  <nav class="page-index" aria-label="全部功能">
    <div v-for="g in groups" :key="g.label">
      <h3 v-if="g.items.length>1"><Icon :name="g.icon"/>{{g.label}}</h3>
      <a v-for="[id,name] in g.items" :key="id" :class="{on:page===id}" :href="'#/'+id" @click="indexOpen=false">
        <small>{{String(1+pages.findIndex(p=>p[0]===id)).padStart(2,'0')}}</small>{{name}}<Icon name="right"/>
      </a>
    </div>
  </nav>
</Drawer>
<div v-if="page==='overview'" class="market-bar">
  <div><b>美股</b>纽约 {{nyDate}}<span>日线 · USD</span></div>
  <nav aria-label="功能中心"><a v-for="g in groups.slice(1)" :key="g.label" :href="'#/'+g.items[0][0]"><Icon :name="g.icon==='panel'?'settings':g.icon"/>{{g.label}}</a></nav>
</div>
</template>
