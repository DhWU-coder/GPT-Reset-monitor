<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { Check, ChevronDown } from '@lucide/vue'
import { request } from './data'

type Model = { id: string; is_default: boolean }
const value = defineModel<string>({ required: true })
const models = ref<Model[]>([])
const input = ref<HTMLInputElement>()
const open = ref(false)
const loading = ref(true)
const failed = ref(false)
const query = ref('')
const active = ref(-1)

// 留空跟随 CLI 默认值，显式选中当前默认模型则固定使用该型号。
const options = computed(() => {
  const text = query.value.trim().toLowerCase()
  if (!text) return [{ id: '', is_default: false }, ...models.value]
  return models.value.filter((m) => m.id.toLowerCase().includes(text))
})

onMounted(async () => {
  try {
    models.value = await request<Model[]>('codex/models')
  } catch {
    failed.value = true
  } finally {
    loading.value = false
  }
})

function show() {
  if (!open.value) {
    // 重开时显示完整列表，已填写的值不作为筛选条件。
    query.value = ''
    active.value = -1
    open.value = true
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
    <label for="codex-model">Codex 模型</label>
    <div class="relative">
      <input
        id="codex-model"
        ref="input"
        v-model="value"
        role="combobox"
        aria-autocomplete="list"
        aria-controls="codex-models"
        :aria-expanded="open"
        :aria-activedescendant="open && active >= 0 ? 'model-option-' + active : undefined"
        placeholder="使用 CLI 默认模型"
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
      <ul id="codex-models" role="listbox" aria-label="可选 Codex 模型">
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
      <small
        role="status"
        class="block px-3 py-2"
        v-if="loading || failed || !models.length || !options.length"
      >
        {{
          loading
            ? '正在读取本机模型…'
            : failed
              ? '无法读取模型列表，可直接输入模型名'
              : !models.length
                ? '暂无可选模型，可直接输入模型名'
                : '没有匹配项，可直接保存输入的模型名'
        }}
      </small>
    </div>
  </div>
</template>

<style scoped>
/* 浮层位于设置对话框内部，限制高度以便小屏操作。 */
#codex-model {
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
