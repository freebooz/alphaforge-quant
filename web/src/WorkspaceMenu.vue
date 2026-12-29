<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue"
import { centers, overview, pageIcon } from "./centers"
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
const currentCenter = computed(() =>
  centers.find(g => g.items.some(([id]) => id === props.current))?.items[0][0]
)
const expanded = ref(new Set<Page>())
const allOpen = computed(() => centers.every(g => expanded.value.has(g.items[0][0])))

function toggleGroup(id:Page) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}
function toggleAll(){
  expanded.value = new Set(allOpen.value ? [] : centers.map(g => g.items[0][0]))
}
function revealCurrent(){
  const active = shell.value?.querySelector<HTMLElement>('[aria-current="page"]')
  if (active?.offsetHeight) active.scrollIntoView({block:"nearest",behavior:"instant"})
}
function showCurrent(){
  if (currentCenter.value) expanded.value.add(currentCenter.value)
  nextTick(revealCurrent)
}
try { folded.value = localStorage.getItem("dq.rail.folded") === "1" }
catch { /* The menu also works without storage. */ }
function toggleFold(){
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
function resize(){ close(); compact.value = narrow.matches; showCurrent() }
onMounted(()=>{ narrow.addEventListener("change",resize); showCurrent() })
onBeforeUnmount(()=>{ narrow.removeEventListener("change",resize); close() })
watch(()=>props.current,()=>{ close(); showCurrent() })
defineExpose({open})
function choose(key: Page){
  close()
  if (props.current === key) showCurrent()
  emit("choose",key)
}
</script>

<template>
  <component :is="compact?'dialog':'aside'" id="workspace-navigation" ref="shell" class="wrap dq-sidebar"
    :class="{'dq-folded':iconsOnly}" aria-label="工作区导航" @click.self="compact&&close()">
    <div class="dq-rail-brand">
      <DubheBrand/>
      <button v-if="compact" aria-label="关闭菜单" @click="close"><Icon name="close"/></button>
    </div>
    <nav class="af-menu" aria-label="全部业务页面">
      <button class="dq-item dq-overview" :data-page="overview.items[0][0]" :aria-label="overview.label"
        :title="iconsOnly?overview.label:undefined" :aria-current="current===overview.items[0][0]?'page':undefined"
        @click="choose(overview.items[0][0])">
        <Icon :name="overview.icon"/><span v-if="!iconsOnly">{{overview.label}}</span>
      </button>
      <div v-if="!iconsOnly" class="dq-menu-head">
        <span>业务中心</span>
        <button class="dq-expand-all" @click="toggleAll">{{allOpen?'收起全部':'展开全部'}}</button>
      </div>
      <div v-for="group in centers" :key="group.label" class="dq-group" :class="{active:currentCenter===group.items[0][0]}">
        <div class="dq-group-head">
          <button class="dq-item" :data-page="group.items[0][0]" :aria-label="group.label"
            :title="iconsOnly?group.label:undefined" :aria-current="current===group.items[0][0]?'page':undefined"
            @click="choose(group.items[0][0])">
            <Icon :name="group.icon"/><span v-if="!iconsOnly">{{group.label}}</span>
          </button>
          <button v-if="!iconsOnly" class="dq-group-toggle" :aria-controls="'pages-'+group.items[0][0]"
            :aria-expanded="expanded.has(group.items[0][0])"
            :aria-label="(expanded.has(group.items[0][0])?'收起':'展开')+group.label"
            @click="toggleGroup(group.items[0][0])"><Icon name="right"/></button>
        </div>
        <div :id="'pages-'+group.items[0][0]" class="dq-subpages"
          v-show="iconsOnly ? currentCenter===group.items[0][0] : expanded.has(group.items[0][0])">
          <button v-for="[id,name] in group.items.slice(1)" :key="id" class="dq-item" :data-page="id"
            :title="iconsOnly?name:undefined" :aria-label="name" :aria-current="current===id?'page':undefined"
            @click="choose(id)">
            <Icon :name="pageIcon(id)"/><span v-if="!iconsOnly">{{name}}</span>
          </button>
        </div>
      </div>
    </nav>
    <button v-if="!compact" class="dq-fold" :aria-expanded="!iconsOnly" :aria-label="iconsOnly?'展开菜单':'收起菜单'"
      :title="iconsOnly?'展开侧栏':undefined" @click="toggleFold">
      <Icon name="collapse"/><span v-if="!iconsOnly">收起侧栏</span>
    </button>
  </component>
</template>
