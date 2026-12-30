<script setup lang="ts">
defineProps<{headers:string[],rows:(string|number|null|undefined)[][]}>()
const numeric=(v:unknown)=>typeof v==='number'||typeof v==='string'&&/^[+−-]?[$¥￥]?[+−-]?[\d,]+(?:\.\d+)?(?:%| USD| 美元| 个百分点)?$/.test(v)
</script>
<template>
<div class="scroll" tabindex="0"><table><thead><tr><th v-for="h in headers" :key="h">{{h}}</th></tr></thead>
<tbody><tr v-for="(row,i) in rows" :key="i"><td v-for="(v,j) in row" :key="j" :class="{'af-number':numeric(v)}" :title="String(v??'—')">{{v??'—'}}</td></tr></tbody></table></div>
<p class="muted" v-if="!rows.length">暂无已核验记录</p>
</template>
