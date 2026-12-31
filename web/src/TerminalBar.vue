<script setup lang="ts">
import DubheBrand from "./DubheBrand.vue"
import Icon from "./Icon.vue"
import AccountMenu from "./AccountMenu.vue"
import SecuritySearch from "./SecuritySearch.vue"
import { centers, overview } from "./centers"
import type { Api, Page, Workbench } from "./research"
import { ref, watchPostEffect, onMounted, onBeforeUnmount } from "vue"

const props=defineProps<{compact?:boolean;page:Page;center:string;username:string;role:Workbench["role"];wall:boolean;api:Api}>()
const emit=defineEmits<{logout:[];fullscreen:[];menu:[];choose:[page:Page]}>()
const labels={data:"数据管理",model:"模型研发",chart:"策略验证",wallet:"模拟交易",panel:"系统运维",grid:"运行总览"}
const navigation=ref<HTMLElement>()
function revealCenter(){
  const nav=navigation.value
  const active=nav?.querySelector<HTMLElement>(`[data-center="${props.center}"],a[aria-current]`)
  if(nav&&active&&nav.scrollWidth>nav.clientWidth)
    active.scrollIntoView({block:"nearest",inline:"nearest",behavior:"instant"})
}
watchPostEffect(revealCenter)
// Resizing the rail can reduce the number of visible centres without changing the active route.
let barObserver:ResizeObserver|undefined
onMounted(()=>{
  const nav=navigation.value
  if(!nav)return
  barObserver=new ResizeObserver(revealCenter)
  barObserver.observe(nav)
})
onBeforeUnmount(()=>barObserver?.disconnect())
function selectCenter(group:typeof centers[number]){
  if(group.icon!==props.center)emit("choose",group.items[0][0])
  emit("menu")
}
</script>
<template>
  <header>
    <div class="wrap top">
      <button v-if="compact" type="button" class="dq-menu-toggle" aria-controls="workspace-navigation"
        aria-label="中心菜单" title="中心菜单" aria-haspopup="dialog" @click="emit('menu')">
        <Icon name="panel"/>
      </button>
      <DubheBrand class="terminal-brand"/>
      <nav ref="navigation" class="dq-centers" aria-label="业务中心">
        <a href="#/overview" :aria-label="overview.label" :aria-current="center===overview.icon?'page':undefined">
          <Icon name="dashboard"/><span>{{labels.grid}}</span>
        </a>
        <button v-for="group in centers" :key="group.icon" type="button" :data-center="group.icon"
          :aria-label="group.label" :aria-current="center===group.icon?'true':undefined"
          aria-controls="workspace-navigation" @click="selectCenter(group)">
          <Icon :name="group.icon==='panel'?'settings':group.icon"/>
          <span>{{labels[group.icon]}}</span>
        </button>
      </nav>
      <SecuritySearch :api="api" :key="page"/>
      <AccountMenu :key="page" :username="username" :role="role" :wall="wall"
        @logout="$emit('logout')" @fullscreen="$emit('fullscreen')"/>
    </div>
  </header>
</template>
