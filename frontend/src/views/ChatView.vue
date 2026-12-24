<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import ConversationSidebar from '../components/ConversationSidebar.vue'
import MessageList from '../components/MessageList.vue'
import SourceDrawer from '../components/SourceDrawer.vue'
import { useChatStore } from '../stores/chat'
import { useHealthStore } from '../stores/health'
import type { ChatMsg, Source } from '../api/types'

const chat = useChatStore()
const health = useHealthStore()

const draft = ref('')
const drawer = ref(false)
const drawerSources = ref<Source[]>([])
const activeSource = ref(0)

// 索引构建提示的补充信息（开始时间 / 后台任务进度），没有则只显示主提示
const buildingDetail = computed(() => {
  const info = health.data?.index_building_info
  const bits: string[] = []
  if (info?.started_at) bits.push(`开始于 ${String(info.started_at).slice(11, 16)}`)
  const p = Number(info?.progress)
  if (Number.isFinite(p) && p > 0 && p < 100) bits.push(`进度 ${Math.round(p)}%`)
  return bits.length ? `（${bits.join(' · ')}）` : ''
})

function send(): void {
  const q = draft.value.trim()
  if (!q || chat.streaming) return
  draft.value = ''
  void health.refresh()
  chat.ask(q)
}

function onKeydown(e: KeyboardEvent): void {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return
  e.preventDefault()
  send()
}

async function openSources(payload: { sources: Source[]; active: number }): Promise<void> {
  if (!payload.sources.length) return
  drawerSources.value = payload.sources
  activeSource.value = payload.active
  drawer.value = true
  await nextTick()
  const node = document.getElementById(`src-${payload.active}`)
  node?.scrollIntoView({ block: 'center' })
}

async function onRetry(msg: ChatMsg): Promise<void> {
  try {
    await chat.retry(msg)
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

onMounted(async () => {
  try {
    await chat.loadConversations()
    if (chat.currentId) await chat.openConversation(chat.currentId)
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
})
</script>

<template>
  <div class="chat-layout">
    <ConversationSidebar />
    <section class="chat-main">
      <header class="chat-head">
        <div class="title">{{ chat.currentTitle }}</div>
        <div class="head-right">
          <span v-if="health.data" class="muted small">
            <template v-if="health.indexBuilding">索引更新中…</template>
            <template v-else>索引 {{ health.data.index_size }} 条 · {{ health.data.index_version || '-' }}</template>
          </span>
        </div>
      </header>

      <div v-if="health.indexBuilding" class="index-building-bar" role="status" aria-live="polite">
        <span class="spinner" aria-hidden="true"></span>
        <span>索引构建中{{ buildingDetail }}：新资料正在入库，期间回答可能基于旧索引或提示资料不足，构建完成后自动生效。</span>
      </div>

      <MessageList
        :messages="chat.messages"
        :loading="chat.loadingTurns"
        @retry="onRetry"
        @open-sources="openSources"
      />

      <div class="composer">
        <el-input
          v-model="draft"
          type="textarea"
          :rows="2"
          resize="none"
          :disabled="chat.streaming"
          placeholder="例如：南邮的转专业条件是什么？（Enter 发送，Shift+Enter 换行）"
          @keydown="onKeydown"
        />
        <el-button v-if="!chat.streaming" type="primary" :disabled="!draft.trim()" @click="send">
          发送
        </el-button>
        <el-button v-else type="danger" plain @click="chat.stop()">停止生成</el-button>
      </div>
      <p class="hint">答案基于校内公开网页与附件检索生成，请以来源原文为准</p>
    </section>

    <SourceDrawer v-model="drawer" :sources="drawerSources" :active="activeSource" />
  </div>
</template>
