<script setup lang="ts">
import { reactive, ref } from 'vue'
import CodexModelPicker from './CodexModelPicker.vue'
import { request, stamp, type Dashboard } from './data'

const props = defineProps<{ data: Dashboard }>()
const emit = defineEmits<{ saved: [] }>()
const { has_api_key, has_x_token, ...initial } = props.data.settings
const config = reactive({ ...initial, api_key: '', x_token: '' })
const error = ref('')
const saving = ref(false)
const clearApi = ref(false)
const clearX = ref(false)
const names: Record<string, string> = {
  feed: 'Tibo 动态',
  history: 'NextReset',
  quota: '个人额度',
  oembed: '原帖核验',
  model: '模型分析',
  x: 'X API',
  notify: '系统通知',
}
// 密钥仅在用户更换时传输，从不把已保存的明文带回浏览器。
async function save() {
  saving.value = true
  try {
    await request('settings?clear_api=' + clearApi.value + '&clear_x=' + clearX.value, config)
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
    <label
      >检查间隔（秒）<input type="number" min="60" max="3600" required v-model.number="config.interval"
    /></label>
    <label
      >帖子分析方式<select v-model="config.provider">
        <option value="codex">本机 Codex CLI</option>
        <option value="api">OpenAI Responses API</option>
        <option value="off">关闭模型分析</option>
      </select></label
    >
    <CodexModelPicker v-if="config.provider === 'codex'" v-model="config.codex_model" />
    <template v-if="config.provider === 'api'">
      <label>API 地址<input type="url" required v-model="config.base_url" /></label>
      <label>模型<input required v-model="config.api_model" /></label>
      <label
        >API Key<input
          type="password"
          autocomplete="new-password"
          :placeholder="has_api_key ? '已保存，更换地址时请重新填写' : '请输入密钥'"
          v-model="config.api_key"
      /></label>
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
    <p v-if="error" class="warn">{{ error }}</p>
    <button class="btn primary w-full" :disabled="saving">保存设置</button>
  </form>
</template>
