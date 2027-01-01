<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  ArrowUpRight,
  Sparkles,
  CircleCheck,
  Clock3,
  Megaphone,
  Ticket,
  CircleDashed,
  MessageCircle,
  CalendarX2,
  BadgeCheck,
} from '@lucide/vue'
import { labels, permalink, stamp, type Post } from './data'

const props = defineProps<{ post: Post; disabled: boolean }>()
const expanded = ref(false)
const kind = computed(() => props.post.analysis?.kind)
const icons = {
  completed: CircleCheck,
  scheduled: Clock3,
  announced: Megaphone,
  hint: CircleDashed,
  other: MessageCircle,
  banked: Ticket,
  cancelled: CalendarX2,
}
// 长帖默认折叠，原文和模型解读均以纯文本显示。
const text = computed(
  () => props.post.text.replace(/\s*https:\/\/t\.co\/\w+$/, '').trim() || props.post.text,
)
const long = computed(() => text.value.length > 245 || text.value.split('\n').length > 5)
</script>
<template>
  <article :class="['post', kind || 'other']">
    <span class="pin"><component :is="kind ? icons[kind] : CircleDashed" /></span>
    <div class="min-w-0 flex-1">
      <div class="flex gap-2.5 items-center">
        <span class="tag">{{
          kind ? labels[kind] : disabled ? '未分析' : post.retry ? '等待重试' : '待分析'
        }}</span>
        <time>{{ stamp(post.at) }}</time>
        <span v-if="post.verified" class="verified" title="已通过 X 核验作者和原帖"><BadgeCheck /></span>
        <a :href="permalink(post.id)" target="_blank" rel="noopener noreferrer" class="original ml-auto"
          >原帖<ArrowUpRight
        /></a>
      </div>
      <p class="posttext" :class="{ clip: !expanded && long }">{{ text }}</p>
      <button class="more" v-if="long" @click="expanded = !expanded">
        {{ expanded ? '收起' : '展开全文' }}
      </button>
      <div class="insight" v-if="post.analysis">
        <Sparkles /><span
          >{{ post.analysis.summary
          }}<template v-if="post.analysis.scope"> · {{ post.analysis.scope }}</template></span
        >
      </div>
    </div>
  </article>
</template>
