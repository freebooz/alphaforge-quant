<script setup lang="ts">
import Icon from "./Icon.vue"
import AccountMenu from "./AccountMenu.vue"
import SecuritySearch from "./SecuritySearch.vue"
import { centers, overview } from "./centers"
import type { Api, Page, Workbench } from "./research"
import { ref, watchPostEffect } from "vue"

const props=defineProps<{compact?:boolean;folded?:boolean;page:Page;center:string;username:string;role:Workbench["role"];wall:boolean;api:Api}>()
const emit=defineEmits<{logout:[];home:[];fullscreen:[];menu:[];fold:[];choose:[page:Page]}>()
const labels={data:"数据管理",model:"模型研发",chart:"策略验证",wallet:"模拟交易",panel:"系统运维",grid:"运行总览"}
const navigation=ref<HTMLElement>()
watchPostEffect(()=>{
  const nav=navigation.value
  const active=nav?.querySelector<HTMLElement>(`[data-center="${props.center}"],a[aria-current]`)
  if(nav&&active&&nav.scrollWidth>nav.clientWidth)
    active.scrollIntoView({block:"nearest",inline:"nearest"})
})
function selectCenter(group:typeof centers[number]){
  if(group.icon!==props.center)emit("choose",group.items[0][0])
  emit("menu")
}
</script>
<template>
  <header>
    <div class="wrap top">
      <button type="button" class="dq-menu-toggle" aria-controls="workspace-navigation"
        :aria-label="compact?'中心菜单':folded?'展开菜单':'收起菜单'"
        :title="compact?'中心菜单':folded?'展开侧栏':'收起侧栏'"
        :aria-haspopup="compact?'dialog':undefined" :aria-expanded="compact?undefined:!folded"
        @click="compact ? emit('menu') : emit('fold')">
        <Icon :name="compact?'panel':'collapse'"/>
      </button>
      <nav ref="navigation" class="dq-centers" aria-label="业务中心">
        <button v-for="group in centers" :key="group.icon" type="button" :data-center="group.icon"
          :aria-label="group.label" :aria-current="center===group.icon?'true':undefined"
          aria-controls="workspace-navigation" @click="selectCenter(group)">
          <Icon :name="group.icon==='panel'?'settings':group.icon"/>
          <span>{{labels[group.icon]}}</span>
        </button>
        <a href="#/overview" :aria-label="overview.label" :aria-current="center===overview.icon?'page':undefined">
          <Icon name="dashboard"/><span>{{labels.grid}}</span>
        </a>
      </nav>
      <SecuritySearch :api="api" :key="page"/>
      <div class="row af-actions">
        <button class="dq-return" type="button" aria-label="返回中心选择" title="返回中心选择" @click="$emit('home')">
          <Icon name="grid"/>
        </button>
      </div>
      <AccountMenu :key="page" :username="username" :role="role" workspace :wall="wall"
        @home="$emit('home')" @logout="$emit('logout')" @fullscreen="$emit('fullscreen')"/>
    </div>
  </header>
</template>
