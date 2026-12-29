<script setup lang="ts">
import Icon from "./Icon.vue"
import AccountMenu from "./AccountMenu.vue"
import SecuritySearch from "./SecuritySearch.vue"
import type { Api, Page, Workbench } from "./research"

defineProps<{page:Page;username:string;role:Workbench["role"];wall:boolean;api:Api}>()
defineEmits<{logout:[];home:[];fullscreen:[];menu:[]}>()
</script>
<template>
  <header>
    <div class="wrap top">
      <button type="button" class="dq-menu-toggle" aria-label="中心菜单" aria-haspopup="dialog"
        aria-controls="workspace-navigation" @click="$emit('menu')"><Icon name="panel"/></button>
      <SecuritySearch :api="api" :key="page"/>
      <div class="row af-actions">
        <button class="dq-return" type="button" aria-label="返回中心选择" title="返回中心选择" @click="$emit('home')">
          <Icon name="grid"/>
        </button>
      </div>
      <AccountMenu :key="page" :username="username" :role="role" workspace :wall="wall"
        @logout="$emit('logout')" @fullscreen="$emit('fullscreen')"/>
    </div>
  </header>
</template>
