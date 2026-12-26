<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import type { ChatMsg, Source } from '../api/types'
import MessageBubble from './MessageBubble.vue'

const props = defineProps<{ messages: ChatMsg[]; loading?: boolean }>()
const emit = defineEmits<{
  (e: 'retry', msg: ChatMsg): void
  (e: 'open-sources', payload: { sources: Source[]; active: number }): void
  (e: 'ask', question: string): void
}>()

const EXAMPLES = [
  '南邮的转专业条件是什么？',
  '南邮国家奖学金的申请条件是什么？',
  '南邮宿舍的住宿费是多少？',
  '南邮推免（保研）政策是什么？',
]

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
      <div v-else-if="!messages.length" class="welcome">
        <h2>你好，我是南邮校园问答助手</h2>
        <p class="welcome-sub">基于校内公开网页与附件的检索增强问答，回答附来源可核对原文</p>
        <div class="welcome-examples">
          <button
            v-for="q in EXAMPLES"
            :key="q"
            type="button"
            class="example-chip"
            @click="emit('ask', q)"
          >
            <span class="example-q" aria-hidden="true">?</span>{{ q }}
          </button>
        </div>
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
