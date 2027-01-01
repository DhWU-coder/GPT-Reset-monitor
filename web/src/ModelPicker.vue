<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { Check, ChevronDown } from '@lucide/vue'
import type { ModelOption } from './data'

const props = defineProps<{ api?: boolean; load?: () => Promise<ModelOption[]> }>()
const field = props.api ? 'api-model' : 'codex-model'
const label = props.api ? 'API 模型' : 'Codex 模型'
const value = defineModel<string>({ required: true })
const models = ref<ModelOption[]>([])
const input = ref<HTMLInputElement>()
const open = ref(false)
const loading = ref(false)
const failed = ref(false)
const query = ref('')
const active = ref(-1)

// 留空跟随 CLI 默认值，显式选中当前默认模型则固定使用该型号。
const options = computed(() => {
  const text = query.value.trim().toLowerCase()
  if (!text && !props.api) return [{ id: '', is_default: false }, ...models.value]
  return models.value.filter((m) => m.id.toLowerCase().includes(text))
})

const message = computed(() => {
  if (!props.load) return '填写 API 地址和密钥后可获取列表，也可以直接输入模型名'
  if (loading.value) return props.api ? '正在获取 API 模型…' : '正在读取本机模型…'
  if (failed.value) return '无法读取模型列表，可直接输入模型名'
  if (!models.value.length) return '暂无可选模型，可直接输入模型名'
  if (!options.value.length) return '没有匹配项，可直接保存输入的模型名'
  return ''
})

// 地址或密钥变动即清空候选项，不覆盖正在编辑的模型名。
watch(
  () => props.load,
  () => {
    models.value = []
    active.value = -1
    loading.value = failed.value = false
  },
)

async function loadOptions() {
  const load = props.load
  if (!load || loading.value || models.value.length) return
  loading.value = true
  failed.value = false
  try {
    const result = await load()
    // 忽略上一个地址或密钥对应的迟到响应。
    if (props.load === load) models.value = result
  } catch {
    if (props.load === load) failed.value = true
  } finally {
    if (props.load === load) loading.value = false
  }
}
onMounted(() => {
  if (!props.api) loadOptions()
})

function show() {
  if (!open.value) {
    // 重开时显示完整列表，已填写的值不作为筛选条件。
    query.value = ''
    active.value = -1
    open.value = true
    loadOptions()
  }
}
function toggle() {
  if (open.value) open.value = false
  else {
    input.value?.focus()
    show()
  }
}
function filter() {
  show()
  query.value = input.value?.value ?? ''
  active.value = -1
}
function choose(id: string) {
  value.value = id
  open.value = false
}
function navigate(event: KeyboardEvent) {
  if (event.isComposing) return
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    show()
    const count = options.value.length
    if (!count) return
    const down = event.key === 'ArrowDown'
    active.value =
      active.value < 0 ? (down ? 0 : count - 1) : (active.value + (down ? 1 : -1) + count) % count
    nextTick(() =>
      document.getElementById('model-option-' + active.value)?.scrollIntoView({ block: 'nearest' }),
    )
  } else if (open.value && (event.key === 'Escape' || event.key === 'Enter')) {
    // 首次 Esc 只收起列表。未用方向键选中候选时，回车保留手填文本。
    event.preventDefault()
    if (event.key === 'Enter' && active.value >= 0) choose(options.value[active.value].id)
    open.value = false
  }
}
</script>

<template>
  <div class="relative min-w-0">
    <label :for="field">{{ label }}</label>
    <div class="relative">
      <input
        :id="field"
        :required="api"
        ref="input"
        v-model="value"
        role="combobox"
        aria-autocomplete="list"
        :aria-controls="field + 's'"
        :aria-expanded="open"
        :aria-activedescendant="open && active >= 0 ? 'model-option-' + active : undefined"
        :placeholder="api ? '选择或输入模型名' : '使用 CLI 默认模型'"
        autocomplete="off"
        spellcheck="false"
        maxlength="100"
        @click="show"
        @input="filter"
        @keydown="navigate"
        @blur="open = false"
      />
      <button
        class="absolute inset-y-0 right-0 w-10 text-[var(--muted)]"
        type="button"
        tabindex="-1"
        :aria-label="open ? '收起模型列表' : '展开模型列表'"
        @mousedown.prevent
        @click="toggle"
      >
        <ChevronDown :class="{ 'rotate-180': open }" />
      </button>
    </div>
    <div v-show="open" class="picker" @mousedown.prevent>
      <ul :id="field + 's'" role="listbox" :aria-label="'可选 ' + label">
        <li
          v-for="(model, index) in options"
          :id="'model-option-' + index"
          :key="model.id"
          role="option"
          :aria-selected="value === model.id"
          :class="{ highlighted: active === index }"
          @click="choose(model.id)"
        >
          <Check :class="{ invisible: value !== model.id }" />
          {{ model.id || '使用 CLI 默认模型' }}
          <small v-if="model.is_default" class="ml-auto">默认</small>
        </li>
      </ul>
      <small v-if="message" role="status" class="block px-3 py-2">{{ message }}</small>
    </div>
  </div>
</template>

<style scoped>
/* 浮层位于设置对话框内部，限制高度以便小屏操作。 */
#codex-model,
#api-model {
  padding-right: 40px;
}
.picker {
  position: absolute;
  z-index: 1;
  inset: calc(100% + 5px) 0 auto;
  max-height: min(198px, 35dvh);
  overflow: auto;
  overscroll-behavior: contain;
  padding: 5px;
  border: 1px solid #414051;
  border-radius: 10px;
  background: #1c1d28;
  box-shadow: 0 12px 32px #05050c70;
}
li {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 8px 10px;
  border-radius: 6px;
  overflow-wrap: anywhere;
  cursor: pointer;
}
li[aria-selected='true'] {
  color: #c3b6ff;
}
li.highlighted,
li:hover {
  background: #36304f;
}
li svg.lucide {
  width: 16px;
  height: 16px;
}
</style>
