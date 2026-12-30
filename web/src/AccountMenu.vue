<script setup lang="ts">
import { nextTick, ref, useId, watch } from "vue"
import { roles, type Workbench } from "./research"
import Icon from "./Icon.vue"

defineProps<{username:string; role:Workbench["role"]; workspace?:boolean; wall?:boolean}>()
defineEmits<{logout:[]; fullscreen:[]; home:[]}>()
const id = useId()
const open = ref(false)
const root = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()

function dismiss() {
  open.value = false
  trigger.value?.focus()
}
function outside(event:Event) {
  if (!root.value?.contains(event.target as Node)) open.value = false
}
watch(open, (visible, _, cleanup) => {
  if (!visible) return
  document.addEventListener("pointerdown", outside, true)
  document.addEventListener("focusin", outside, true)
  cleanup(() => {
    document.removeEventListener("pointerdown", outside, true)
    document.removeEventListener("focusin", outside, true)
  })
})

async function move(step:number) {
  open.value = true
  await nextTick()
  if (!open.value || !panel.value) return
  const items = [...panel.value.querySelectorAll<HTMLElement>("a,button")].filter(el=>el.getClientRects().length)
  const index = items.findIndex(item => item === document.activeElement)
  const next = index < 0 ? (step > 0 ? 0 : items.length - 1) : (index + step + items.length) % items.length
  items[next]?.focus()
}
</script>

<template>
  <div ref="root" class="dq-account" @keydown.esc="open && dismiss()"
    @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)">
    <button ref="trigger" type="button" class="dq-user" aria-label="登录用户"
      :aria-controls="id" :aria-expanded="open" :title="username" @click="open=!open">
      <span class="dq-avatar" aria-hidden="true">{{username.slice(0,1).toUpperCase()}}</span>
      <strong class="af-identity">{{username}}</strong>
      <Icon name="down"/>
    </button>
    <div v-show="open" :id="id" ref="panel" class="dq-account-panel" role="group" aria-label="用户菜单">
      <div class="dq-profile">
        <strong>{{username}}</strong>
        <span>{{roles[role]}}</span>
      </div>
      <a href="#/audit" @click="dismiss"><Icon name="shield"/>权限与审计</a>
      <button v-if="workspace" class="mobile-home" type="button" @click="dismiss(); $emit('home')"><Icon name="grid"/>返回中心选择</button>
      <button v-if="workspace" type="button" @click="dismiss(); $emit('fullscreen')">
        <Icon name="display"/>{{wall?'退出全屏':'全屏展示'}}
      </button>
      <button type="button" class="dq-signout" @click="open=false; $emit('logout')"><Icon name="logout"/>退出登录</button>
    </div>
  </div>
</template>

<style scoped>
.dq-account {position:relative;min-width:0;max-width:208px;font:var(--dq-ui-size)/1.45 var(--dq-font-sans)}
.dq-account .dq-user {
  display:flex;align-items:center;gap:9px;max-width:100%;min-height:44px;
  padding:0 6px 0 0;border:0;border-radius:var(--dq-radius-full);background:none;
  color:var(--dq-white);font:inherit;cursor:pointer;
}
.dq-user strong {white-space:nowrap;min-width:0;overflow:hidden;text-overflow:ellipsis}
.dq-avatar {
  display:grid;place-items:center;flex:none;width:42px;height:42px;border-radius:50%;
  color:var(--dq-text-inverse);background:var(--dq-avatar);font-size:var(--dq-h3);font-weight:600;
}
.dq-account .dq-user .icon {flex:none;width:15px;height:15px;color:var(--dq-text-secondary);transition:transform var(--dq-fast)}
.dq-user:is(:hover,[aria-expanded=true]) {background:var(--dq-primary-subtle)}
.dq-user[aria-expanded=true] .icon {transform:rotate(180deg);color:var(--dq-primary-light)}
.dq-account-panel {
  position:absolute;inset-inline-end:0;top:calc(100% + 8px);z-index:var(--dq-z-dropdown);
  width:min(232px,calc(100vw - 32px));max-height:calc(100dvh - 88px);overflow:auto;
  padding:6px;border-radius:var(--dq-radius-xl);background:var(--dq-bg-dropdown);
  color:var(--dq-white);box-shadow:var(--dq-shadow-dropdown);
}
.dq-profile {display:grid;gap:3px;padding:10px 12px 12px;overflow-wrap:anywhere}
.dq-profile span {font-size:var(--dq-small);color:var(--dq-cobalt-light)}
.dq-account-panel :is(a,button) {
  display:flex;align-items:center;gap:12px;width:100%;min-height:44px;
  padding:8px 12px;font:inherit;text-decoration:none;background:none;
  color:inherit;cursor:pointer;border:0;border-radius:var(--dq-radius-md);
}
.dq-account-panel :is(a,button):hover {background:var(--dq-primary-subtle)}
.dq-account-panel :is(a,button):focus-visible {outline:2px solid var(--dq-border-focus);outline-offset:-2px}
.dq-account-panel .icon {width:18px;height:18px;color:var(--dq-primary-light)}
.dq-account-panel .dq-signout,.dq-signout .icon {color:var(--dq-risk-emergency)}
.dq-account-panel button.dq-signout:hover {background:var(--dq-bg-danger)}
@media(min-width:601px){.dq-account-panel button.mobile-home{display:none}}
@media(max-width:900px) {
  .dq-account .dq-user {gap:6px;padding-inline-end:2px}
  .dq-avatar {width:34px;height:34px}
}
@media(prefers-reduced-motion:reduce) {.dq-user .icon {transition:none}}
@media(forced-colors:active) {.dq-account-panel {outline:1px solid CanvasText}}
</style>
