<script setup lang="ts">
// 等间距曲线穿过两处波峰，描绘重置周期，在窄屏上随卡片自适应。
const lines = Array.from({ length: 38 }, (_, i) => {
  const t = i / 37
  return [
    'M -5',
    146 + 76 * t,
    'C 94',
    158 + 35 * t,
    '113',
    12 + 228 * t,
    '225',
    98 + 54 * t,
    'S 345',
    259 - 190 * t,
    '443',
    93 - 53 * t,
    'S 541',
    27 + 122 * t,
    '599',
    48 + 160 * t,
  ].join(' ')
})
</script>
<template>
  <svg viewBox="0 0 570 245" preserveAspectRatio="none" class="wave" aria-hidden="true">
    <defs>
      <linearGradient id="ink">
        <stop stop-color="#8873ff" stop-opacity="0" />
        <stop offset=".35" stop-color="#9c79ff" />
        <stop offset=".64" stop-color="#8060ff" />
        <stop offset=".81" stop-color="#c0a1ff" />
        <stop offset="1" stop-color="#8066ff" />
      </linearGradient>
      <pattern id="stars" width="26" height="26" patternUnits="userSpaceOnUse">
        <circle cx="1" cy="1" r=".8" fill="#bcb3ff" opacity=".28" />
      </pattern>
      <radialGradient id="shine">
        <stop stop-color="#ad91ff" stop-opacity=".45" />
        <stop offset="1" stop-color="#7c5bff" stop-opacity="0" />
      </radialGradient>
    </defs>
    <path fill="url(#stars)" d="M0 0H570V245H0Z" />
    <ellipse cx="420" cy="116" rx="225" ry="106" fill="url(#shine)" opacity=".6" />
    <path
      v-for="(line, i) in lines"
      :key="i"
      :d="line"
      stroke="url(#ink)"
      stroke-width="1"
      :opacity="0.26 + 0.5 * (i / 38) ** 2"
      fill="none"
    />
    <g
      v-for="(p, i) in [
        [129, 63],
        [273, 168],
        [380, 51],
        [472, 124],
        [499, 60],
        [326, 124],
        [208, 111],
      ]"
      :key="i"
    >
      <circle :cx="p[0]" :cy="p[1]" :r="i % 2 ? 12 : 7" fill="url(#shine)" />
      <circle :cx="p[0]" :cy="p[1]" :r="i % 2 ? 2.2 : 1.4" fill="#e6e2ff" />
    </g>
  </svg>
</template>
