<script setup lang="ts">
import {onMounted,ref,onBeforeUnmount} from "vue"
import Icon from "./Icon.vue"

defineProps<{title:string;wide?:boolean}>()
const emit=defineEmits<{close:[]}>()
const modal=ref<HTMLDialogElement>()
let trigger:HTMLElement|null=null
let scroll: {el:HTMLElement,left:number,top:number}[]=[]
function dismiss(){
 if(!modal.value?.open)return
 modal.value.close()
 if(trigger?.isConnected){
  trigger.focus({preventScroll:true})
  for(const {el,left,top} of scroll)el.scrollTo({left,top,behavior:"instant"})
 }
 emit("close")
}
onMounted(()=>{
 trigger=document.activeElement instanceof HTMLElement?document.activeElement:null
 for(let el=trigger?.parentElement;el;el=el.parentElement){
  if(el.scrollHeight>el.clientHeight||el.scrollWidth>el.clientWidth)scroll.push({el,top:el.scrollTop,left:el.scrollLeft})
 }
 modal.value?.showModal()
 window.addEventListener("popstate",dismiss)
})
onBeforeUnmount(()=>{
 window.removeEventListener("popstate",dismiss)
 modal.value?.close()
})
</script>

<template>
 <dialog ref="modal" class="drawer" :class="{'drawer-wide':wide}" :aria-label="title"
   @cancel.prevent="dismiss" @click.self="dismiss">
  <div class="drawer-head">
   <h2>{{title}}</h2>
   <button type="button" class="plain drawer-close" autofocus aria-label="关闭" title="关闭 (Esc)" @click="dismiss"><Icon name="close"/></button>
  </div>
  <div class="drawer-body"><slot/></div>
 </dialog>
</template>

<style scoped>
dialog.drawer {
 --inset:clamp(15px,2vw,26px);
 position:fixed;inset:0 0 0 auto;margin:0;padding:0;width:var(--dq-drawer-width);
 height:100dvh;max-width:100vw;max-height:100dvh;overflow:hidden;overscroll-behavior:contain;
 border:0;border-radius:0;color:var(--body);text-align:left;
 background:var(--dq-bg-drawer);
 box-shadow:var(--dq-shadow-modal);overflow-wrap:anywhere;
}
.drawer[open]{display:grid;grid-template-rows:auto minmax(0,1fr);animation:slide-in var(--dq-shift) cubic-bezier(.2,.75,.25,1)}
.drawer::backdrop{background:var(--dq-bg-overlay)}
.drawer-head{display:flex;align-items:center;justify-content:space-between;gap:14px;min-height:64px;
 padding:10px var(--inset);background:var(--deep)}
.drawer-head h2{margin:0;display:flex;align-items:center;gap:10px;font-size:var(--dq-h2);line-height:1.5}
.drawer-head h2::before{content:"";width:3px;height:18px;flex:none;border-radius:2px;background:var(--accent)}
.drawer-head button.drawer-close{flex:none;display:grid;place-items:center;width:36px;height:36px;padding:0;border-radius:8px}
.drawer-body{min-width:0;overflow:auto;overscroll-behavior:contain;scrollbar-width:thin;scrollbar-color:var(--line) transparent;
 padding:var(--inset);padding-bottom:calc(var(--inset) + env(safe-area-inset-bottom));font-size:var(--dq-ui-size);line-height:1.65}
.drawer-body :deep(.af-box){min-width:0}
.drawer-body :deep(pre){white-space:pre-wrap;word-break:break-word}
.drawer-body :deep(.af-table){max-width:100%}
@keyframes slide-in{from{transform:translateX(100%)}to{transform:translateX(0)}}
@media(prefers-reduced-motion:reduce){.drawer[open]{animation:none}}
</style>
