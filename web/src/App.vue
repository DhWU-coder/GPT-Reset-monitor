<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  Activity,
  ArrowUpRight,
  ChevronDown,
  CircleCheck,
  Clock3,
  History,
  LayoutDashboard,
  Link2,
  Radio,
  RefreshCw,
  Settings2,
  X,
  ShieldCheck,
  TriangleAlert,
} from '@lucide/vue'
import Calendar from './Calendar.vue'
import PostItem from './PostItem.vue'
import Preferences from './Preferences.vue'
import Quota from './Quota.vue'
import Wave from './Wave.vue'
import {
  clock,
  countdown,
  day,
  elapsed,
  hour,
  labels,
  request,
  stamp,
  timeOfDay,
  type Dashboard,
  type Post,
} from './data'

const data = ref<Dashboard>()
const now = ref(clock())
const offline = ref(false)
const busy = ref(false)
const cachedUntil = ref(0)
const tab = ref('overview')
const signals = ref(true)
const limit = ref(6)
const modal = ref('')
const dialog = ref<HTMLDialogElement>()
const link = ref('')
const imported = ref<Post>()
const error = ref('')
const importing = ref(false)
const upcoming = computed(() => data.value?.upcoming)
const nextTime = computed(() => upcoming.value?.expected)
const filtered = computed(
  () => data.value?.posts.filter((p) => !signals.value || p.analysis?.kind !== 'other') || [],
)
const stale = computed(() => {
  const h = data.value?.health.feed
  const threshold = Math.max(1800, (data.value?.settings.feed_interval ?? 60) + 300)
  return h?.error || h?.stale || (h?.data_at && h.data_at < now.value - threshold)
})
const forecast = computed(() => {
  if (nextTime.value)
    return nextTime.value > now.value ? countdown(nextTime.value - now.value) : '等待重置确认'
  switch (upcoming.value?.kind) {
    case 'announced':
      return '已预告，时间待定'
    case 'hint':
      return '可能重置，待确认'
    case 'cancelled':
      return '重置延期或取消'
    default:
      return '暂无明确预告'
  }
})
const resets = computed(() => data.value?.history.filter((e) => e.kind === 'completed') || [])
// 只描述已记录的间隔，不将历史平均值当成预告。
const meanGap = computed(() => {
  const recent = resets.value.slice(0, 11)
  if (recent.length < 2) return ''
  return ((recent[0].at - recent[recent.length - 1].at) / (recent.length - 1) / 86400).toFixed(1)
})
// 显示真实截止时间。命中缓存不会推进上次检查时间。
function sourceStatus(name: string) {
  const state = data.value?.health[name]
  if (!state?.next_at || state.busy) return '检查中'
  if (state.next_at <= now.value) return '等待更新'
  const label = state.error ? '重试' : '下次检查'
  const at = Math.ceil(state.next_at)
  return label + ' ' + (day(at) === day(now.value) ? timeOfDay(at) : stamp(at))
}
let timer: number
let nextCheck = 0
// 仅更新界面数据，不用页面轮询触发采集和计费。
async function update() {
  if (busy.value) return
  busy.value = true
  try {
    const state = await request<Dashboard>('dashboard')
    data.value = state
    offline.value = false
    if (imported.value && !imported.value.analysis)
      imported.value =
        state.posts.find((p) => p.id === imported.value?.id) ||
        (await request<Post>('posts/' + imported.value.id))
    nextCheck = clock() + (state.analyzing || state.refreshing ? 2 : 10)
  } catch {
    offline.value = true
    nextCheck = clock() + 4
  } finally {
    busy.value = false
  }
}
async function refresh() {
  try {
    const result = await request<{ started: string[] }>('refresh', {})
    cachedUntil.value = result.started.length ? 0 : clock() + 3
    await update()
  } catch {
    offline.value = true
  }
}
function open(which: string) {
  modal.value = which
  error.value = ''
  link.value = ''
  imported.value = undefined
  dialog.value?.showModal()
}
function close() {
  modal.value = ''
  dialog.value?.close()
}
function saved() {
  close()
  update()
}
async function submit() {
  error.value = ''
  importing.value = true
  imported.value = undefined
  try {
    const r = await request<{ id: string }>('posts', { url: link.value })
    imported.value = await request<Post>('posts/' + r.id)
    await update()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    importing.value = false
  }
}
onMounted(() => {
  update()
  timer = window.setInterval(() => {
    now.value = clock()
    if (now.value >= nextCheck) update()
  }, 1000)
})
onUnmounted(() => clearInterval(timer))
</script>
<template>
  <header>
    <div class="wrap top">
      <div class="brand"><img src="/logo.svg" alt="" />Reset Monitor</div>
      <nav>
        <button :class="{ active: tab === 'overview' }" @click="tab = 'overview'">
          <LayoutDashboard />监控概览
        </button>
        <button :class="{ active: tab === 'history' }" @click="tab = 'history'"><History />重置历史</button>
      </nav>
      <div class="controls">
        <span class="live" :class="{ problem: offline || stale }"
          ><i />{{ offline ? '连接中断' : stale ? '数据延迟' : !data?.checked ? '同步中' : '监控中' }}</span
        >
        <button aria-label="设置" class="gear" @click="open('settings')" :disabled="!data">
          <Settings2 />
        </button>
      </div>
    </div>
  </header>
  <main class="wrap" v-if="data">
    <section class="toolbar">
      <h1>{{ tab === 'overview' ? 'Codex 额度监控' : '重置历史' }}</h1>
      <div class="actions">
        <small class="checked">{{ data.checked ? '上次检查 ' + timeOfDay(data.checked) : '同步中' }}</small>
        <button class="btn" @click="refresh" :disabled="data.refreshing" aria-label="刷新">
          <RefreshCw :class="{ spin: data.refreshing }" /><span>刷新</span>
        </button>
        <button class="btn primary" @click="open('import')"><Link2 />分析帖子</button>
      </div>
    </section>
    <div v-if="now < cachedUntil" role="status" class="mb-4 text-sm text-violet-300">
      尚未到下一次检查时间，已显示缓存数据。
    </div>
    <div
      class="notice"
      v-if="
        offline ||
        stale ||
        data.health.history?.error ||
        (data.health.model?.error && data.settings.provider !== 'off')
      "
    >
      <TriangleAlert />{{
        offline
          ? '无法连接本机服务，正在重试'
          : stale
            ? 'Tibo 动态来源延迟，当前展示最近同步的数据'
            : data.health.history?.error
              ? '历史来源暂时不可用，已保留上次记录'
              : '模型分析失败，将自动重试。' + data.health.model?.error
      }}
      <button @click="open('settings')">查看设置</button>
    </div>
    <div v-if="tab === 'overview'" class="columns hero">
      <section class="panel forecast">
        <Wave />
        <h2><Radio />下一次额外重置</h2>
        <div class="headline">{{ forecast }}</div>
        <p v-if="nextTime">预计 {{ day(nextTime) }} {{ hour(nextTime) }} · 北京时间</p>
        <p v-else-if="upcoming">{{ upcoming.summary }}</p>
        <p v-else>正在关注 Tibo 的最新消息</p>
        <a
          v-if="data.latest"
          class="last"
          :href="data.latest.url"
          target="_blank"
          rel="noopener noreferrer"
        >
          <Clock3 />上次重置公告 <b>{{ stamp(data.latest.at) }}</b><i />{{ elapsed(now - data.latest.at)
          }}<ArrowUpRight />
        </a>
        <small v-else class="last">暂无历史公告</small>
      </section>
      <Quota :data="data" :now="now" />
    </div>
    <div class="columns content">
      <section class="panel feed" v-if="tab === 'overview'">
        <div class="section-head">
          <h2>
            <Activity />Tibo 动态<a
              href="https://x.com/thsottiaux"
              target="_blank"
              rel="noopener noreferrer"
              >@thsottiaux</a
            >
          </h2>
          <div class="switch">
            <button @click="signals = false" :class="{ on: !signals }">全部</button>
            <button @click="signals = true" :class="{ on: signals }">重置相关</button>
          </div>
        </div>
        <div v-if="data.analyzing" class="working"><RefreshCw class="spin" />正在分析新帖…</div>
        <PostItem
          v-for="p in filtered.slice(0, limit)"
          :key="p.id"
          :post="p"
          :disabled="data.settings.provider === 'off'"
        />
        <div v-if="!filtered.length" class="empty">
          {{ data.refreshing ? '正在同步 Tibo 动态…' : '暂无符合条件的帖子' }}
        </div>
        <button class="load" v-if="filtered.length > limit" @click="limit += 8">
          查看更多 <ChevronDown />
        </button>
      </section>
      <section v-else class="panel history">
        <h2><History />公告记录</h2>
        <small
          >共 {{ resets.length }} 次额度重置，{{
            data.history.length - resets.length
          }}
          次重置卡发放。按公告或确认时间记录。</small
        >
        <p class="mt-2 mb-3 text-sm text-violet-300" v-if="meanGap">
          最近 {{ Math.min(resets.length - 1, 10) }} 个重置间隔平均为 {{ meanGap }} 天
        </p>
        <a
          v-for="event in data.history"
          :key="event.id"
          :href="event.url"
          target="_blank"
          rel="noopener noreferrer"
          :class="event.kind"
        >
          <span>{{ day(event.at) }}　{{ hour(event.at) }}</span
          ><span class="tag">{{ labels[event.kind] }}</span>
          <small>{{ event.inferred ? '模型判断' : 'NextReset' }}</small><ArrowUpRight />
        </a>
        <div v-if="!data.history.length" class="empty">暂无历史记录</div>
      </section>
      <aside>
        <Calendar :now="now" :events="data.history" />
        <section class="panel sources">
          <h2><ShieldCheck />监控状态</h2>
          <div class="source">
            <a href="https://codex-reset.com/" target="_blank" rel="noopener noreferrer"
              >Tibo 时间线 <ArrowUpRight
            /></a>
            <span :class="{ warn: stale }">{{ sourceStatus('feed') }}</span>
          </div>
          <div class="source">
            <a href="https://nextreset.org/developers/" target="_blank" rel="noopener noreferrer"
              >NextReset <ArrowUpRight
            /></a>
            <span :class="{ warn: data.health.history?.error }">{{ sourceStatus('history') }}</span>
          </div>
          <div v-if="data.settings.x_enabled" class="source">
            <span>X API</span><span :class="{ warn: data.health.x?.error }">{{ sourceStatus('x') }}</span>
          </div>
          <div class="source">
            <span>个人额度</span>
            <span :class="{ warn: data.settings.quota && data.health.quota?.error }">{{
              data.settings.quota ? sourceStatus('quota') : '已关闭'
            }}</span>
          </div>
          <div class="source">
            <span>模型分析</span
            ><span>{{
              { api: 'Responses API', codex: 'Codex CLI', off: '已关闭' }[data.settings.provider]
            }}</span>
          </div>
        </section>
      </aside>
    </div>
    <footer>时间均为北京时间（UTC+8） · 公告不代表个人额度已到账</footer>
  </main>
  <div v-else class="empty">{{ offline ? '本机服务未响应，正在重试…' : '正在加载监控数据…' }}</div>
  <dialog ref="dialog" @cancel="close" @click.self="close">
    <div class="dialog" v-if="data && modal">
      <div class="section-head">
        <h2>{{ modal === 'settings' ? '监控设置' : '分析帖子' }}</h2>
        <button aria-label="关闭" @click="close"><X /></button>
      </div>
      <Preferences v-if="modal === 'settings'" :data="data" @saved="saved" />
      <template v-else>
        <form class="form" @submit.prevent="submit">
          <label
            >Tibo 的 X 帖子链接<input
              type="url"
              v-model.trim="link"
              placeholder="https://x.com/thsottiaux/status/…"
              required
          /></label>
          <small>核验发帖人并结合近期动态分析。已分析的帖子直接显示保存的结果。</small>
          <p class="warn" v-if="error">{{ error }}</p>
          <button class="btn primary" :disabled="importing">
            {{ importing ? '读取中…' : data.settings.provider === 'off' ? '仅导入原帖' : '读取并分析' }}
          </button>
        </form>
        <PostItem v-if="imported" :post="imported" :disabled="data.settings.provider === 'off'" />
        <div v-if="imported?.analysis" class="working"><CircleCheck />已保存</div>
      </template>
    </div>
  </dialog>
</template>
