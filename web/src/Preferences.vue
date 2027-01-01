<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import ModelPicker from './ModelPicker.vue'
import { request, stamp, type Dashboard, type ModelOption } from './data'

const props = defineProps<{ data: Dashboard }>()
const emit = defineEmits<{ saved: [] }>()
const { has_api_key, has_x_token, feed_interval, history_interval, quota_interval, ...initial } =
  props.data.settings
// 分钟显示到小数点后两位，再换算并四舍五入到整秒，能保留所有已有的秒数。
const minutes = (seconds: number) => Number((seconds / 60).toFixed(2))
const periods = reactive({
  feed_interval: minutes(feed_interval),
  history_interval: minutes(history_interval),
  quota_interval: minutes(quota_interval),
})
const intervals = [
  { field: 'feed_interval', name: 'Tibo 动态', min: 1 },
  { field: 'history_interval', name: 'NextReset', min: 5 },
  { field: 'quota_interval', name: '个人额度', min: 1 },
] as const
const config = reactive({ ...initial, api_key: '', x_token: '' })
const error = ref('')
const saving = ref(false)
const clearApi = ref(false)
const clearX = ref(false)
const apiAddress = computed(() => config.base_url.trim().replace(/\/+$/, ''))
const reuseKey = computed(() => has_api_key && !clearApi.value && apiAddress.value === initial.base_url)
// 切换地址时同时丢弃旧地址下尚未保存的密钥。
watch(
  apiAddress,
  () => {
    config.api_key = ''
  },
  { flush: 'sync' },
)

const loadCodex = () => request<ModelOption[]>('codex/models')
const loadApi = computed(() => {
  const base_url = apiAddress.value
  const api_key = config.api_key.trim()
  if (!base_url || (!api_key && !reuseKey.value)) return undefined
  // 展开下拉框时才查询，避免用户输入密钥时逐字符发起请求。
  return () => request<ModelOption[]>('models', { base_url, api_key })
})
const names: Record<string, string> = {
  feed: 'Tibo 动态',
  history: 'NextReset',
  quota: '个人额度',
  oembed: '原帖核验',
  model: '模型分析',
  x: 'X API',
  notify: '系统通知',
}
// 占用按实际文件字节数换算，包含数据库辅助文件和日志备份。
function fileSize(bytes: number) {
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 ** 2) return (bytes / 1024).toFixed(1) + ' KB'
  return (bytes / 1024 ** 2).toFixed(1) + ' MB'
}

// 密钥仅在用户更换时传输，从不把已保存的明文带回浏览器。
async function save() {
  saving.value = true
  try {
    await request('settings?clear_api=' + clearApi.value + '&clear_x=' + clearX.value, {
      ...config,
      feed_interval: Math.round(periods.feed_interval * 60),
      history_interval: Math.round(periods.history_interval * 60),
      quota_interval: config.quota ? Math.round(periods.quota_interval * 60) : quota_interval,
    })
    emit('saved')
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    saving.value = false
  }
}
</script>
<template>
  <form @submit.prevent="save" class="form">
    <fieldset>
      <legend class="mb-2">检查间隔（分钟）</legend>
      <div class="grid grid-cols-3 gap-3">
        <label
          v-for="item in intervals"
          :key="item.field"
          :class="{ 'opacity-50': item.field === 'quota_interval' && !config.quota }"
        >
          <small>{{ item.name }}</small>
          <input
            type="number"
            :min="item.min"
            max="60"
            step="any"
            required
            :disabled="item.field === 'quota_interval' && !config.quota"
            v-model.number="periods[item.field]"
          />
        </label>
      </div>
      <small class="block mt-2">可填 1 至 60 分钟，NextReset 最短 5 分钟。手动刷新也会使用缓存。</small>
    </fieldset>
    <label
      >帖子分析方式<select v-model="config.provider">
        <option value="codex">本机 Codex CLI</option>
        <option value="api">OpenAI Responses API</option>
        <option value="off">关闭模型分析</option>
      </select></label
    >
    <ModelPicker v-if="config.provider === 'codex'" v-model="config.codex_model" :load="loadCodex" />
    <template v-if="config.provider === 'api'">
      <label>API 地址<input type="url" required v-model="config.base_url" /></label>
      <label
        >API Key<input
          type="password"
          autocomplete="new-password"
          :required="!reuseKey"
          :placeholder="reuseKey ? '已保存，留空继续使用' : '请输入当前地址对应的密钥'"
          v-model="config.api_key"
      /></label>
      <ModelPicker api v-model="config.api_model" :load="loadApi" />
    </template>
    <label class="toggle">读取个人 Codex 额度<input type="checkbox" v-model="config.quota" /></label>
    <label class="toggle">macOS 重置通知<input type="checkbox" v-model="config.notifications" /></label>
    <label class="toggle"
      >额外启用 X 官方 API（按量计费）<input type="checkbox" v-model="config.x_enabled"
    /></label>
    <label v-if="config.x_enabled"
      >Bearer Token<input
        type="password"
        autocomplete="new-password"
        :placeholder="has_x_token ? '已保存，留空不修改' : '请输入 X 令牌'"
        v-model="config.x_token"
    /></label>
    <label class="toggle" v-if="has_api_key && config.provider !== 'api'"
      >删除已保存的 API Key<input type="checkbox" v-model="clearApi"
    /></label>
    <label class="toggle" v-if="has_x_token && !config.x_enabled"
      >删除已保存的 X 令牌<input type="checkbox" v-model="clearX"
    /></label>
    <small
      >本机 CLI 调用会消耗 Codex 额度。密钥仅保存在本机数据库，未加密。默认数据源可能延迟或漏报。</small
    >
    <details>
      <summary>查看各来源的同步状态</summary>
      <div class="source" v-for="(v, k) in data.health" :key="k">
        <span>{{ names[k] }}</span>
        <span :class="{ warn: v.error || v.stale }">{{
          v.error || (v.stale ? '数据滞后' : v.ok ? stamp(v.data_at || v.ok) : '未同步')
        }}</span>
      </div>
    </details>
    <section class="storage">
      <label class="grid grid-cols-[1fr_7rem] items-center gap-2">
        历史帖子保留天数
        <input
          type="number"
          min="0"
          step="1"
          required
          v-model.number="config.retention_days"
          aria-describedby="retention-help"
        />
      </label>
      <small id="retention-help" class="block mt-2">
        填 0 永久保留。每天北京时间 03:00 按发帖时间清理过期帖子和分析结果，重置历史和统计不受影响。
      </small>
      <dl class="grid grid-cols-2 gap-x-6 gap-y-2 mt-3">
        <div>
          <dt>历史帖子</dt>
          <dd>{{ data.storage.post_count }} 条</dd>
        </div>
        <div>
          <dt>数据库</dt>
          <dd>{{ fileSize(data.storage.database_bytes) }}</dd>
        </div>
        <div>
          <dt>日志文件</dt>
          <dd>{{ fileSize(data.storage.log_bytes) }}</dd>
        </div>
        <div>
          <dt>上次清理</dt>
          <dd>{{ data.storage.last_cleanup ? stamp(data.storage.last_cleanup) : '暂无' }}</dd>
        </div>
      </dl>
    </section>
    <p v-if="error" class="warn">{{ error }}</p>
    <button class="btn primary w-full" :disabled="saving">保存设置</button>
  </form>
</template>
