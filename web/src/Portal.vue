<script setup lang="ts">
import { defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref } from "vue"
import Icon from "./Icon.vue"
import AccountMenu from "./AccountMenu.vue"
import DubheBrand from "./DubheBrand.vue"
import StudioCopyright from "./StudioCopyright.vue"
import { centers, legacyPage, pageIcon, shortcuts } from "./centers"
import {members,primary,provideActivity,summary,clock} from "./workspaceActivity"
import {attention} from "./runtime"
import { pages, roles, type Workbench } from "./research"
import crystalSheet from "./brand/center-crystal.png"
import "./portal.css"

const Workspace = defineAsyncComponent(() => import("./App.vue"))
const username = ref(""), password = ref(""), show = ref(false)
const busy = ref(true), ready = ref(false), dev = ref(false), error = ref("")
const localLogin = ref(false)
const environment = ref(""), role = ref<Workbench["role"]>()
const destination = ref(""), title = ref<HTMLElement>()
const useLineIcons = ref(false)
// Pick the corresponding crystal from the original 4 × 2 icon sheet.
const crystals: Record<string, number> = {data:0, model:2, chart:3, wallet:6, panel:7}
function crystalPosition(icon:string) {
  const slot = crystals[icon]
  return {"--sheet-x":(slot%4+.5)*-25+"%", "--sheet-y":slot<4?"-25%":"-75%"}
}

let active: AbortController | undefined
let credential = ""
const {snapshot,status}=provideActivity(role,()=>credential,()=>reset(true))
function tile(icon:string){
  const row=primary(members(snapshot.value,icon))
  return {label:status.value==='已连接'?row?.state:snapshot.value?'数据已过期':status.value,
    warn:status.value!=='已连接'||row&&attention(row)}
}
function route() {
  const id = location.hash.slice(2).split("?")[0]
  return pages.some(([key]) => key === id) || id === "trade-control" || id === "schedule" ? id : ""
}
function syncRoute() {
  destination.value = route()
  if (!destination.value) {
    document.title = (role.value ? "选择业务中心" : "登录工作区") + " · 天枢量化"
    nextTick(() => title.value?.focus())
  }
}
function openRisk() { location.hash = "#/risk" }
function locationHome() { location.hash = "#/centers" }
function revoke(token: string) {
  if (!token.startsWith("local.")) return
  void fetch("/api/v1/auth/logout", {
    method:"POST", keepalive:true, headers:{Authorization:"Bearer "+token}
  }).catch(() => {})
}
function reset(expired = false) {
  if (!expired) revoke(credential)
  active?.abort()
  credential = ""
  role.value = undefined
  password.value = ""
  show.value = false
  history.replaceState(null, "", location.pathname)
  syncRoute()
  void configure(expired ? "会话已失效，请重新登录" : "")
}
async function configure(message = "") {
  active?.abort()
  const request = active = new AbortController()
  busy.value = true
  ready.value = dev.value = localLogin.value = false
  username.value = ""
  error.value = message
  try {
    const res = await fetch("/health/ready", {cache:"no-store", signal:request.signal})
    if (!res.ok) throw Error("工作区未就绪，请检查服务连接")
    const info = await res.json()
    if (request.signal.aborted) return
    if (!info.ready || info.live_trading !== false || !["paper","research"].includes(info.environment))
      throw Error("未能验证运行环境，禁止进入工作台。")
    environment.value = info.environment
    dev.value = info.login_required === false
    localLogin.value = info.local_login === true && !dev.value
    username.value = dev.value ? "dev" : ""
    ready.value = true
  } catch (e) {
    if (!request.signal.aborted) error.value = e instanceof Error ? e.message : "工作区未就绪，请检查服务连接"
  } finally {
    if (!request.signal.aborted) busy.value = false
  }
}
async function signIn() {
  if (busy.value) return
  if (!ready.value) return configure()
  const request = active = new AbortController()
  busy.value = true
  error.value = ""
  const account = username.value.trim()
  const local = localLogin.value && !Object.hasOwn(roles,account.toLowerCase())
  let token = dev.value || local ? "" : password.value.trim()
  try {
    if (local) {
      const login = await fetch("/api/v1/auth/login", {
        method:"POST",signal:request.signal,cache:"no-store",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({username:account,password:password.value})
      })
      if (!login.ok) throw Error(login.status === 429 ? "尝试过于频繁，请稍后重试" :
        login.status === 401 ? "用户名或密码错误" : "登录失败，请检查连接")
      const session = await login.json()
      if (typeof session.token !== "string" || !session.token.startsWith("local.") || session.role !== "research")
        throw Error("会话无效，请重新登录")
      token = session.token
    }
    const res = await fetch("/api/v1/workbench", {
      signal:request.signal, cache:"no-store", headers:token ? {Authorization:"Bearer "+token} : {}
    })
    if (!res.ok) throw Error(res.status === 401 ? "用户名或访问令牌错误" :
      res.status === 429 ? "尝试过于频繁，请稍后重试" : "登录失败，请检查连接")
    const user: Workbench = await res.json()
    if (request.signal.aborted) return
    if (!Object.hasOwn(roles,user.role) || user.role !== (local ? "research" : account.toLowerCase()) ||
        (user.role === "dev") !== dev.value) throw Error("请使用与当前访问令牌对应的角色名")
    credential = token
    role.value = user.role
    password.value = ""
    show.value = false
    syncRoute()
  } catch (e) {
    if (local) revoke(token)
    if (!request.signal.aborted) error.value = e instanceof Error ? e.message : "连接失败，请重试"
  } finally {
    if (!request.signal.aborted) busy.value = false
  }
}
onMounted(async () => {
  const args = new URLSearchParams(location.search)
  const old = args.get("center") || args.get("workspace")
  const target = old && legacyPage(old)
  if (!location.hash && target) {
    const url = new URL(location.href)
    url.searchParams.delete("center")
    url.searchParams.delete("workspace")
    url.hash = "#/" + target
    history.replaceState(null, "", url)
  }
  syncRoute()
  window.addEventListener("hashchange", syncRoute)
  await configure()
  // Only the local development mode permits direct links without a token.
  if (ready.value && dev.value && destination.value) await signIn()
})
onBeforeUnmount(() => {
  active?.abort()
  window.removeEventListener("hashchange",syncRoute)
  revoke(credential)
  credential = ""
})
</script>
<template>
 <Workspace v-if="role && destination" :token="credential" :username="username" :environment="environment" :role="role"
    @home="locationHome" @logout="reset()" @expired="reset(true)" />
 <div v-else class="af-portal" :class="{signed:role}">
  <div class="af-bar">
   <DubheBrand/>
   <div v-if="role" class="af-account">
    <button v-if="role==='dev'||role==='risk'" class="dq-stop" @click="openRisk">风险控制</button>
    <AccountMenu :username="username" :role="role" @logout="reset()"/>
   </div>
  </div>
  <main class="dq-portal-main" :key="role" tabindex="-1">
  <div v-if="!role" class="af-login">
   <div class="af-lead">
    <div class="dq-signature"><b>DUBHE</b><span lang="en">AlphaForge Quant</span></div>
    <h1>天枢量化<span>研究平台</span></h1>
    <p>量化投研 · 独立验证 · 受控模拟</p>
   </div>
   <form @submit.prevent="signIn" class="af-form" aria-labelledby="dq-login-heading">
    <div class="dq-heading">
     <h2 id="dq-login-heading">登录工作区</h2>
    </div>
    <label for="af-user">用户名</label>
    <div class="af-field">
     <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="7" r="4"/><path d="M4 21v-2a8 6 0 0 1 16 0v2"/></svg>
     <input id="af-user" v-model.trim="username" :readonly="dev" autocomplete="username" :required="ready" :disabled="!ready || busy" :placeholder="localLogin ? '请输入用户名' : '请输入角色名，如 research'"/>
    </div>
    <label for="af-password">密码</label>
    <div class="af-field">
     <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="10" width="16" height="11" rx="3"/><path d="M7 10V7a5 5 0 0 1 10 0v3M12 14v3"/></svg>
     <input id="af-password" v-model="password" :type="show?'text':'password'" autocomplete="current-password" :required="ready && !dev" :disabled="!ready || dev || busy" :placeholder="dev ? '本机开发环境无需密码' : localLogin ? '请输入密码' : '请输入访问令牌'"/>
     <button class="af-eye" :disabled="dev || !ready" type="button" :aria-label="show?'隐藏密码':'显示密码'" @click="show=!show">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12Q12 -3 22 12Q12 27 2 12Z"/><circle cx="12" cy="12" r="3.4"/><path v-if="!show" d="M3 3l18 18"/></svg>
     </button>
    </div>
    <p v-if="error" class="af-error" role="alert">{{error}}</p>
    <button type="submit" :disabled="busy">{{busy?'连接中…':!ready?'重新连接':'登录'}}<Icon name="arrow"/></button>
    <small v-if="ready" class="af-security"><Icon name="shield"/>{{dev?"本机开发环境 · 使用本机开发身份":localLogin?"本机账号登录 · 仅限模拟环境":"使用已配置的角色名和访问令牌登录"}}</small>
   </form>
  </div>
  <div v-else class="af-select">
   <p v-if="error" role="alert">{{error}}</p>
   <div class="af-select-heading">
    <h1 tabindex="-1" ref="title">选择业务中心</h1>
    <nav class="dq-common" aria-label="快捷入口">
     <a v-for="[id,name] in shortcuts" :key="id" :href="'#/'+id">
      <Icon :name="pageIcon(id)"/>{{name}}<Icon name="arrow"/>
     </a>
    </nav>
   </div>
   <div class="af-activity" role="status">
    <Icon name="signal"/>运行动态 · {{status}}
    <span v-if="snapshot">{{status==='已连接'?'服务采样':'上次采样'}} {{clock(snapshot.observed)}}</span>
   </div>
   <nav class="af-tiles" aria-label="功能中心">
    <section v-for="(group,index) in centers" :key="group.items[0][0]" class="af-center" :aria-label="group.label">
     <a class="af-center-entry" :href="'#/'+group.items[0][0]" :aria-label="group.label">
      <span class="af-tilehead" aria-hidden="true">
       <span class="af-symbol" :style="crystalPosition(group.icon)">
        <img v-if="!useLineIcons" :src="crystalSheet" alt="" draggable="false" @error="useLineIcons=true"/>
        <Icon v-else :name="group.icon"/>
       </span>
       <span class="af-sequence">{{String(index+1).padStart(2,"0")}}</span>
      </span>
      <strong>{{group.label}}<Icon name="arrow"/></strong>
     </a>
     <div class="af-activity-tile">
      <b :class="{warn:tile(group.icon).warn}">{{tile(group.icon).label}}</b>
      <span>{{snapshot?summary(snapshot,group.icon):'等待读取队列'}}</span>
     </div>
     <div class="af-center-pages">
      <a v-for="[id,name] in group.items.slice(1)" :key="id" :href="'#/'+id">
       <Icon :name="pageIcon(id)"/>{{name}}<Icon name="right"/>
      </a>
     </div>
    </section>
   </nav>
  </div>
  </main>
  <footer class="af-bottom"><StudioCopyright> 版权所有</StudioCopyright></footer>
 </div>
</template>
