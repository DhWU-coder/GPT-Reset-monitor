<script setup lang="ts">
import { computed, ref } from 'vue'
import { CalendarDays, ChevronLeft, ChevronRight, ArrowUpRight } from '@lucide/vue'
import { day, hour, labels, type Event } from './data'

const props = defineProps<{ events: Event[]; now: number }>()
const offset = ref(0)
const selected = ref('')
const current = computed(() => day(props.now))
const month = computed(() => {
  const dt = new Date(current.value.slice(0, 7) + '-01T00:00:00Z')
  dt.setUTCMonth(dt.getUTCMonth() + offset.value)
  return dt
})
const prefix = computed(() => month.value.toISOString().slice(0, 7))
const dates = computed(() => {
  // 周一为每行第一列，明确区分本月与相邻两个月。
  const start = month.value.getTime() - ((month.value.getUTCDay() + 6) % 7) * 86400000
  const end = Date.UTC(month.value.getUTCFullYear(), month.value.getUTCMonth() + 1, 1)
  const count = Math.ceil((end - start) / 604800000) * 7
  return Array.from({ length: count }, (_, i) => {
    const key = new Date(start + i * 86400000).toISOString().slice(0, 10)
    return {
      key,
      dim: !key.startsWith(prefix.value),
      events: props.events.filter((e) => day(e.at) === key),
    }
  })
})
const chosen = computed(() => dates.value.find((d) => d.key === selected.value))
function shift(n: number) {
  offset.value += n
  selected.value = ''
}
</script>
<template>
  <section class="panel calendar">
    <div class="flex justify-between items-center">
      <h2><CalendarDays />重置日历</h2>
      <div class="month">
        <button @click="shift(-1)" aria-label="上个月"><ChevronLeft /></button>
        <button title="回到本月" @click="shift(-offset)">
          {{ month.getUTCFullYear() }} 年 {{ month.getUTCMonth() + 1 }} 月
        </button>
        <button @click="shift(1)" aria-label="下个月"><ChevronRight /></button>
      </div>
    </div>
    <div class="dates">
      <small v-for="w in '一二三四五六日'" :key="w">{{ w }}</small>
      <button
        v-for="d in dates"
        :key="d.key"
        :disabled="d.dim || !d.events.length"
        :class="{
          today: d.key === current,
          dim: d.dim,
          chosen: d.key === selected,
          marked: d.events.length && !d.dim,
        }"
        :aria-label="d.key + '，' + d.events.length + ' 条记录'"
        @click="selected = selected === d.key ? '' : d.key"
      >
        {{ Number(d.key.slice(-2)) }}
        <span v-if="!d.dim"
          ><i v-for="k in [...new Set(d.events.map((e) => e.kind))]" :class="k" :key="k"
        /></span>
      </button>
    </div>
    <div class="legend">
      <span><i class="completed" />额度重置</span><span><i class="banked" />重置卡</span
      ><span><i class="today-mark" />今天</span>
    </div>
    <div v-if="chosen" class="day-records">
      <a v-for="e in chosen.events" :key="e.id" :href="e.url" target="_blank" rel="noopener noreferrer"
        >{{ day(e.at) }} · {{ hour(e.at) }} {{ labels[e.kind] }} <ArrowUpRight
      /></a>
    </div>
  </section>
</template>
