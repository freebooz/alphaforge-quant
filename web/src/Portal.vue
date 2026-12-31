<script setup lang="ts">
import { loadPage } from "./pageLoader"
import { hasNewBuild } from "./buildVersion"
import PageLoadState from "./PageLoadState.vue"
import { provide, onBeforeUnmount, onMounted, ref } from "vue"
import Icon from "./Icon.vue"
import DubheBrand from "./DubheBrand.vue"
import StudioCopyright from "./StudioCopyright.vue"
import { legacyPage } from "./centers"
import { provideActivity } from "./workspaceActivity"
import { pages, roles, type Workbench } from "./research"
import "./portal.css"

const Markets = loadPage(() => import("./Markets.vue"))
const multi=ref(false), markets=ref(false)
const updateAvailable=ref(false)
let postponed=false
async function checkBuild(){
  if(document.hidden || postponed || updateAvailable.value)return
  if(await hasNewBuild())updateAvailable.value=true
}
function postponeUpdate(){
  postponed=true
  updateAvailable.value=false
}
const identity=ref<Workbench["role"]>()
const selectedMarket=ref(""), panel=ref("")
let session=""
provide("selectedMarket",selectedMarket)
provide("storageScope",()=>JSON.stringify([username.value,selectedMarket.value]))
function leaveRoom(){
 if(!credential.startsWith("room."))return
 void fetch("/api/v1/workbench/leave", {
   method:"POST", keepalive:true, headers:{Authorization:"Bearer "+credential}
 }).catch(()=>{})
}
function selectMarket(more=false){
 if(!multi.value || !identity.value)return
 leaveRoom()
 panel.value=more?selectedMarket.value:""
 selectedMarket.value=""
 role.value=undefined
 credential=session
 history.replaceState(null,"",location.pathname)
 destination.value=""
 markets.value=true
}
provide("returnMarkets",()=>selectMarket())
provide("manageMarket",()=>selectMarket(true))
function workbench(code:string,ticket:string){
 selectedMarket.value=code
 panel.value=""
 credential=ticket||session
 markets.value=false
 history.replaceState(null,"","#/overview")
 role.value=identity.value
 syncRoute()
}
const Workspace = loadPage(() => import("./App.vue"))
const username = ref(""), password = ref(""), show = ref(false)
const busy = ref(true), ready = ref(false), dev = ref(false), error = ref("")
const localLogin = ref(false)
const environment = ref(""), role = ref<Workbench["role"]>()
const destination = ref("")
let active: AbortController | undefined
let credential = ""
provideActivity(role,()=>credential,expireWorkspace)
function route() {
  const id = location.hash.slice(2).split("?")[0]
  return pages.some(([key]) => key === id) || id === "trade-control" || id === "schedule" ? id : ""
}
function syncRoute() {
  const target = route()
  // Replace retired portal links without adding an extra history entry.
  if (!target && (role.value || location.hash.split("?")[0] === "#/centers")) {
    history.replaceState(null, "", "#/overview")
  }
  destination.value = target || route()
  if (!role.value) document.title = "登录工作区 · 恒丰量化"
}
// A room ticket may expire independently. The market picker checks the
// original session again before issuing another ticket. Never replay writes.
function expireWorkspace(){
 void checkBuild()
 if(multi.value&&identity.value&&credential.startsWith("room.")){
  selectMarket()
  return
 }
 reset(true)
}
function revoke(token: string) {
  if (!token.startsWith("local.")) return
  void fetch("/api/v1/auth/logout", {
    method:"POST", keepalive:true, headers:{Authorization:"Bearer "+token}
  }).catch(() => {})
}
function reset(expired = false) {
  leaveRoom()
  if (!expired) revoke(session)
  session=selectedMarket.value=panel.value=""
  active?.abort()
  credential = ""
  identity.value=undefined
  markets.value = false
  role.value = undefined
  password.value = ""
  show.value = false
  history.replaceState(null, "", location.pathname)
  syncRoute()
  void configure(expired ? "登录已过期或服务已更新，请重新登录并选择市场" : "")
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
    multi.value=info.workspaces===true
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
  let loginRole: Workbench["role"] = "research"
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
      if (typeof session.token !== "string" || !session.token.startsWith("local.") || !Object.hasOwn(roles,session.role) || session.role==="dev")
        throw Error("会话无效，请重新登录")
      loginRole = session.role
      token = session.token
    }
    const scoped = multi.value
    const res = await fetch(scoped?"/api/v1/spaces":"/api/v1/workbench", {
      signal:request.signal, cache:"no-store", headers:token ? {Authorization:"Bearer "+token} : {}
    })
    if (!res.ok) throw Error(res.status === 401 ? "用户名或访问令牌错误" :
      res.status === 429 ? "尝试过于频繁，请稍后重试" : "登录失败，请检查连接")
    const user: Workbench = await res.json()
    if (request.signal.aborted) return
    if (!Object.hasOwn(roles,user.role) || user.role !== (local ? loginRole : account.toLowerCase()) ||
        (user.role === "dev") !== dev.value) throw Error("请使用与当前访问令牌对应的角色名")
    session = credential = token
    identity.value=user.role
    if(scoped) {
      history.replaceState(null,"",location.pathname)
      destination.value=""
      markets.value=true
    }
    else role.value = user.role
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
  document.addEventListener("visibilitychange", checkBuild)
  await configure()
  // Only the local development mode permits direct links without a token.
  if (ready.value && dev.value && destination.value) await signIn()
})
onBeforeUnmount(() => {
  active?.abort()
  window.removeEventListener("hashchange",syncRoute)
  document.removeEventListener("visibilitychange",checkBuild)
  leaveRoom()
  revoke(session)
  credential = ""
})
</script>
<template>
 <Markets v-if="markets" :panel="panel" :token="session" :username="username" @logout="reset()" @expired="reset(true)" @open="workbench"/>
 <Workspace v-else-if="role && destination" :key="selectedMarket" :token="credential" :username="username" :environment="environment" :role="role"
    @logout="reset()" @expired="expireWorkspace" />
 <div v-else class="af-portal">
  <div class="af-bar">
   <DubheBrand/>
  </div>
  <main class="dq-portal-main" tabindex="-1">
  <div class="af-login">
   <div class="af-lead">
    <h1>恒丰量化<span>投资研究平台</span></h1>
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
     <button class="af-eye" :title="show?'隐藏密码':'显示密码'" :disabled="dev || !ready" type="button" :aria-label="show?'隐藏密码':'显示密码'" @click="show=!show">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12Q12 -3 22 12Q12 27 2 12Z"/><circle cx="12" cy="12" r="3.4"/><path v-if="!show" d="M3 3l18 18"/></svg>
     </button>
    </div>
    <p v-if="error" class="af-error" role="alert">{{error}}</p>
    <button type="submit" :disabled="busy">{{busy?'连接中…':!ready?'重新连接':'登录'}}<Icon name="arrow"/></button>
    <small v-if="ready" class="af-security"><Icon name="shield"/>{{dev?"本机开发环境 · 使用本机开发身份":multi?"本机账号登录 · 管理员可使用 research 和访问令牌":localLogin?"本机账号登录 · 仅限模拟环境":"使用已配置的角色名和访问令牌登录"}}</small>
   </form>
  </div>
  </main>
  <footer class="af-bottom"><StudioCopyright> 版权所有</StudioCopyright></footer>
 </div>
 <PageLoadState v-if="updateAvailable" update @dismiss="postponeUpdate"/>
</template>
