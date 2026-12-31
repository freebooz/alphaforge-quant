<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { hasNewBuild } from './buildVersion'

defineOptions({ inheritAttrs: false })
const props = defineProps<{ loading?: boolean; update?: boolean }>()
const emit = defineEmits<{ dismiss: [] }>()
const changed = ref(props.update)
onMounted(async () => {
  if (!props.loading && !props.update) changed.value = await hasNewBuild()
})
function reload() {
  window.location.reload()
}
</script>
<template>
  <section class="page-load-state" :class="{ 'update-notice': update }" :role="loading || update ? 'status' : 'alert'">
    <span v-if="loading">正在加载页面资源…</span>
    <template v-else>
      <strong>{{ changed ? '工作台已更新' : '页面资源加载失败' }}</strong>
      <span>{{ changed ? '请刷新以加载新版页面。' : '请检查服务连接后刷新页面。' }}刷新前请保存更改，刷新后可能需要重新登录。</span>
      <button type="button" @click="reload">刷新页面</button>
      <button v-if="update" type="button" class="later" @click="emit('dismiss')">稍后</button>
    </template>
  </section>
</template>
<style scoped>
.page-load-state{box-sizing:border-box;display:flex;flex-wrap:wrap;align-items:center;gap:10px 14px;max-width:100%;padding:14px 16px;border:1px solid #245184;border-radius:6px;background:#041d40;color:#eff6ff;font-size:15px;line-height:1.55}
.page-load-state strong{color:#ffcd87}
.page-load-state span{flex:1 1 280px}
.page-load-state button{padding:6px 14px;min-height:36px;border:1px solid #4589d5;border-radius:5px;background:#0965d8;color:#fff;font:inherit;cursor:pointer}
.page-load-state .later{background:transparent}
.page-load-state button:focus-visible{outline:2px solid #65aeff;outline-offset:3px}
.update-notice{position:fixed;z-index:1200;inset:auto 12px 12px;margin-inline:auto;max-width:850px;max-height:90dvh;overflow:auto}
</style>
