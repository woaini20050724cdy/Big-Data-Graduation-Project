<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import type { ChatMsg, Source } from '../api/types'
import MessageBubble from './MessageBubble.vue'

const props = defineProps<{ messages: ChatMsg[]; loading?: boolean }>()
const emit = defineEmits<{
  (e: 'retry', msg: ChatMsg): void
  (e: 'open-sources', payload: { sources: Source[]; active: number }): void
}>()

const box = ref<HTMLElement | null>(null)
const stick = ref(true)

function onScroll(): void {
  const el = box.value
  if (!el) return
  stick.value = el.scrollHeight - el.scrollTop - el.clientHeight < 120
}

function toBottom(): void {
  const el = box.value
  if (el) el.scrollTop = el.scrollHeight
}

// 只在「用户已在底部」时自动滚动，避免打断向上翻历史的用户
watch(
  () => {
    const last = props.messages[props.messages.length - 1]
    return `${props.messages.length}:${last ? last.text.length : 0}`
  },
  () => {
    if (stick.value) nextTick(toBottom)
  },
)
watch(
  () => props.messages.length,
  () => {
    stick.value = true
    nextTick(toBottom)
  },
)
</script>

<template>
  <div ref="box" class="msg-list" @scroll="onScroll">
    <div class="msg-list-inner">
      <div v-if="loading" class="empty-tip">加载会话记录…</div>
      <div v-else-if="!messages.length" class="empty-tip">
        输入问题开始提问，例如「南邮的转专业条件是什么？」
      </div>
      <MessageBubble
        v-for="(m, i) in messages"
        :key="i"
        :msg="m"
        :last="i === messages.length - 1"
        @retry="emit('retry', $event)"
        @open-sources="emit('open-sources', $event)"
      />
    </div>
  </div>
</template>
