<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { GaugeChart } from 'echarts/charts'
import { init, use, type ECharts } from 'echarts/core'
import { SVGRenderer } from 'echarts/renderers'
import { ChartPie, ChevronRight } from '@lucide/vue'
import { stamp, countdown, type Dashboard } from './data'

use([GaugeChart, SVGRenderer])
const props = defineProps<{ data: Dashboard; now: number }>()
const index = ref(0)
const ring = ref<HTMLElement>()
let chart: ECharts
const windows = computed(() => props.data.quota?.windows || [])
const current = computed(() => windows.value[index.value] || windows.value[0])
const remaining = computed(() => Math.max(0, 100 - (current.value?.used ?? 100)))
const duration = computed(() => {
  const n = current.value?.minutes
  return n === 10080 ? '每周额度' : n ? (n % 60 ? n + ' 分钟额度' : n / 60 + ' 小时额度') : '当前额度'
})
// 图表使用 SVG 精确显示可用比例，文字由普通 DOM 渲染。
function draw() {
  chart.setOption({
    series: [
      {
        type: 'gauge',
        startAngle: 90,
        endAngle: -270,
        radius: '92%',
        silent: true,
        progress: {
          show: true,
          roundCap: true,
          width: 10,
          itemStyle: {
            color: {
              type: 'linear',
              x: 0,
              y: 0,
              x2: 1,
              y2: 1,
              colorStops: [
                { offset: 0, color: '#cec4ff' },
                { offset: 1, color: '#8664ff' },
              ],
            },
          },
        },
        axisLine: { lineStyle: { width: 10, color: [[1, '#30303d']] } },
        pointer: { show: false },
        axisLabel: { show: false },
        axisTick: { show: false },
        splitLine: { show: false },
        detail: { show: false },
        data: [{ value: remaining.value }],
      },
    ],
  })
}
onMounted(() => {
  chart = init(ring.value!, undefined, { renderer: 'svg', width: 132, height: 132 })
  draw()
})
watch(remaining, draw)
onBeforeUnmount(() => chart.dispose())
</script>
<template>
  <section class="panel quota">
    <div class="flex items-center justify-between">
      <h2><ChartPie />我的 Codex 额度</h2>
      <small v-if="data.settings.quota && data.health.quota?.error" class="warn">读取失败</small>
      <small v-else-if="data.quota?.credits">重置卡 × {{ data.quota.credits }}</small>
      <button v-if="windows.length > 1" class="subtle" @click="index = (index + 1) % windows.length">
        切换周期 <ChevronRight />
      </button>
    </div>
    <div class="quota-body">
      <div class="quota-ring">
        <div ref="ring"></div>
        <div class="ring-label">
          <strong>{{ current ? remaining + '%' : '—' }}</strong><small>剩余额度</small>
        </div>
      </div>
      <div v-if="current" class="quota-info">
        <span>{{ duration }}</span>
        <p>已使用 {{ current.used }}%</p>
        <span>下次常规重置</span>
        <p :title="current.at && current.at > now ? countdown(current.at - now) : ''">
          {{ current.at ? stamp(current.at) : '时间未知' }}
        </p>
      </div>
      <small v-else class="leading-6">{{
        !data.settings.quota ? '额度读取已关闭' : data.health.quota?.error || '正在读取本机额度…'
      }}</small>
    </div>
    <small v-if="current?.increased && now - current.increased < 86400">
      {{ stamp(current.increased) }} 观测到剩余额度增加
    </small>
  </section>
</template>
