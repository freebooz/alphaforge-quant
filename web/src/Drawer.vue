<script setup lang="ts">
import {onMounted,ref,onBeforeUnmount} from 'vue'
import Icon from './Icon.vue'
defineProps<{title:string}>()
const emit=defineEmits<{close:[]}>()
const modal=ref<HTMLDialogElement>()
onMounted(()=>modal.value?.showModal())
onBeforeUnmount(()=>modal.value?.close())
</script>
<template>
<dialog ref="modal" class="drawer" :aria-label="title" @close="emit('close')" @click.self="modal?.close()">
<div class="sheet">
<div class="top"><h2>{{title}}</h2><button class="plain square" aria-label="关闭" @click="modal?.close()"><Icon name="close"/></button></div>
<slot/>
</div></dialog>
</template>
