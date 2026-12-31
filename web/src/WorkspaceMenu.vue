<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue"
import { centers, overview, pageIcon, menuLabel, centerLabel } from "./centers"
import type { Page } from "./research"
import Icon from "./Icon.vue"
import DubheBrand from "./DubheBrand.vue"

const props = defineProps<{current:Page}>()
const emit = defineEmits<{choose:[page:Page]}>()
const narrow = window.matchMedia("(max-width: 900px)")
const compact = ref(narrow.matches)
const folded = ref(false)
const iconsOnly = computed(() => !compact.value && folded.value)
const shell = ref<HTMLElement>()
const widthKey = "dq.rail.width"
const minimum = 160, initial = 216, maximum = 320
const viewport = ref(window.innerWidth)
const preferred = ref(initial)
const limit = computed(() => Math.max(minimum, Math.min(maximum, viewport.value - 720)))
const width = computed(() => Math.min(preferred.value, limit.value))
const drag = ref<{id:number; start:number; original:number; handle:HTMLElement}>()

function saveWidth(){
  try { localStorage.setItem(widthKey,String(preferred.value)) }
  catch { /* Storage can be disabled in private browsing. */ }
}
function resetWidth(){
  preferred.value = initial
  saveWidth()
}
function setWidth(value:number){
  preferred.value = Math.max(minimum,Math.min(limit.value,Math.round(value)))
}
function beginDrag(event:PointerEvent){
  if(event.button!==0 || !event.isPrimary || drag.value) return
  const handle = event.currentTarget as HTMLElement
  handle.setPointerCapture(event.pointerId)
  drag.value = {id:event.pointerId,start:event.clientX-width.value,original:preferred.value,handle}
}
function moveDrag(event:PointerEvent){
  if(drag.value?.id===event.pointerId) setWidth(event.clientX-drag.value.start)
}
function finishDrag(event?:PointerEvent){
  const active = drag.value
  if(!active || (event && event.pointerId!==active.id)) return
  drag.value = undefined
  if(event?.type==="pointerup") saveWidth()
  else preferred.value = active.original
  if(active.handle.hasPointerCapture(active.id)) active.handle.releasePointerCapture(active.id)
}
function adjustWidth(event:KeyboardEvent){
  const step = event.shiftKey ? 1 : 8
  switch(event.key){
    case "Escape": finishDrag(); return
    case "ArrowLeft": setWidth(width.value-step); break
    case "ArrowRight": setWidth(width.value+step); break
    case "Home": setWidth(minimum); break
    case "End": setWidth(limit.value); break
    case "Enter": resetWidth(); return
    default: return
  }
  event.preventDefault()
  saveWidth()
}
const currentCenter = computed(() =>
  centers.find(group => group.items.some(([id]) => id === props.current)) ?? overview
)
function revealCurrent(){
  const active = shell.value?.querySelector<HTMLElement>('[aria-current="page"]')
  if (active?.offsetHeight) active.scrollIntoView({block:"nearest",behavior:"instant"})
}
function showCurrent(){
  nextTick(revealCurrent)
}
try {
  folded.value = localStorage.getItem("dq.rail.folded") !== "0"
  const saved = Number(localStorage.getItem(widthKey))
  if(Number.isInteger(saved) && saved>=minimum && saved<=maximum) preferred.value=saved
}
catch { /* The menu also works without storage. */ }
function toggleFold(){
  finishDrag()
  folded.value = !folded.value
  try { localStorage.setItem("dq.rail.folded", folded.value ? "1" : "0") }
  catch { /* Only the saved preference is optional. */ }
  showCurrent()
}
function open(){
  if(shell.value instanceof HTMLDialogElement){
    shell.value.showModal()
    showCurrent()
  }
}
function close(){
  if(shell.value instanceof HTMLDialogElement) shell.value.close()
}
function resize(){
  viewport.value=window.innerWidth
  if(compact.value===narrow.matches) return
  finishDrag()
  close()
  compact.value=narrow.matches
  showCurrent()
}
onMounted(()=>{ window.addEventListener("resize",resize); showCurrent() })
onBeforeUnmount(()=>{ window.removeEventListener("resize",resize); finishDrag(); close() })
watch(()=>props.current,showCurrent)
defineExpose({open,compact,width})
function choose(key: Page){
  close()
  if (props.current === key) showCurrent()
  emit("choose",key)
}
</script>

<template>
  <component :is="compact?'dialog':'aside'" id="workspace-navigation" ref="shell" class="wrap dq-sidebar"
    :class="{'dq-folded':iconsOnly,'dq-resizing':drag,'dq-slim':!compact && width<206}" aria-label="工作区导航" @click.self="compact&&close()">
    <div class="dq-rail-brand">
      <DubheBrand/>
      <button v-if="compact" aria-label="关闭菜单" title="关闭菜单" @click="close"><Icon name="close"/></button>
    </div>
    <nav class="af-menu" :aria-label="currentCenter.label">
      <div class="dq-menu-head">
        <span v-if="!iconsOnly" :title="currentCenter.label">{{centerLabel(currentCenter)}}</span>
        <button v-if="!compact" class="dq-rail-toggle" type="button" :aria-expanded="!folded"
          aria-controls="workspace-navigation" :aria-label="folded?'展开菜单':'收起菜单'"
          :title="folded?'展开菜单':'收起菜单'" @click="toggleFold">
          <Icon :name="folded?'railOpen':'railClose'"/>
        </button>
      </div>
      <div v-for="group in [overview,...centers]" :key="group.icon" v-show="group===currentCenter"
        class="dq-subpages" :data-group="group.icon">
        <button v-for="[id,name] in group.items" :key="id" class="dq-item" :data-page="id"
          :title="name" :aria-label="menuLabel(id,name)===name ? name : menuLabel(id,name)+' · '+name" :aria-current="current===id?'page':undefined"
          @click="choose(id)">
          <Icon :name="pageIcon(id)"/><span v-if="!iconsOnly">{{menuLabel(id,name)}}</span>
        </button>
      </div>
    </nav>
    <div v-if="!compact && !iconsOnly" class="dq-rail-handle" tabindex="0" role="separator"
      aria-label="调整侧栏宽度" aria-orientation="vertical" aria-controls="workspace-navigation"
      :aria-valuemin="minimum" :aria-valuemax="limit" :aria-valuenow="width" :aria-valuetext="width+' 像素'"
      title="左右拖动或按方向键调整宽度，双击恢复默认"
      @pointerdown="beginDrag" @pointermove="moveDrag" @pointerup="finishDrag"
      @pointercancel="finishDrag" @lostpointercapture="finishDrag" @dblclick="resetWidth" @keydown="adjustWidth"/>
  </component>
</template>
