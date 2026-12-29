<script setup lang="ts">
defineProps<{headers:string[],rows:(string|number|null|undefined)[][]}>()
</script>
<template>
<div class="scroll" tabindex="0"><table><thead><tr><th v-for="h in headers" :key="h">{{h}}</th></tr></thead>
<tbody><tr v-for="(row,i) in rows" :key="i"><td v-for="(v,j) in row" :key="j" :title="String(v??'—')">{{v??'—'}}</td></tr></tbody></table></div>
<p class="muted" v-if="!rows.length">暂无已核验记录</p>
</template>
