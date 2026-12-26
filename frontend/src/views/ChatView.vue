<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import ConversationSidebar from '../components/ConversationSidebar.vue'
import MessageList from '../components/MessageList.vue'
import SourceDrawer from '../components/SourceDrawer.vue'
import Splitter from '../components/Splitter.vue'
import { useChatStore } from '../stores/chat'
import { useHealthStore } from '../stores/health'
import type { ChatMsg, Source } from '../api/types'

const chat = useChatStore()
const health = useHealthStore()

const draft = ref('')
const drawer = ref(false)
const drawerSources = ref<Source[]>([])
const activeSource = ref(1)

// 可拖拽分栏宽度（Splitter 会用 localStorage 恢复并落盘）
const sideW = ref(260)
const panelW = ref(400)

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
  void chat.ask(q)
}

function askExample(q: string): void {
  if (chat.streaming) return
  void health.refresh()
  void chat.ask(q)
}

function onKeydown(e: KeyboardEvent): void {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return
  e.preventDefault()
  send()
}

async function openSources(payload: { sources: Source[]; active: number }): Promise<void> {
  if (!payload.sources.length) return
  drawerSources.value = payload.sources
  activeSource.value = payload.active || 1
  drawer.value = true
  await nextTick()
  document.getElementById(`src-${activeSource.value}`)?.scrollIntoView({ block: 'center' })
}

async function onRetry(msg: ChatMsg): Promise<void> {
  try {
    await chat.retry(msg)
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

// 回到空对话时收起来源面板，避免展示上一题的来源
watch(
  () => chat.messages.length,
  (n) => {
    if (!n) drawer.value = false
  },
)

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
    <ConversationSidebar :width="sideW" />
    <Splitter
      v-model="sideW"
      :min="200"
      :max="380"
      :default-size="260"
      side="left"
      persist-key="njupt_ui_sidebar_w"
    />
    <section class="chat-main">
      <header class="chat-head">
        <div class="title">{{ chat.currentTitle }}</div>
        <div class="head-right">
          <span v-if="health.data" class="index-chip">
            <template v-if="health.indexBuilding">索引更新中…</template>
            <template v-else>
              索引 {{ health.data.index_size }} 条 · <span class="mono">{{ health.data.index_version || '-' }}</span>
            </template>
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
        @ask="askExample"
      />

      <div class="composer-wrap">
        <div class="composer">
          <el-input
            v-model="draft"
            type="textarea"
            :autosize="{ minRows: 1, maxRows: 6 }"
            resize="none"
            :disabled="chat.streaming"
            placeholder="输入你的问题，例如：南邮的转专业条件是什么？"
            @keydown="onKeydown"
          />
          <el-button v-if="!chat.streaming" type="primary" :disabled="!draft.trim()" @click="send">
            发送
          </el-button>
          <el-button v-else type="danger" plain @click="chat.stop()">停止</el-button>
        </div>
        <div class="composer-foot">
          <span>Enter 发送 · Shift+Enter 换行</span>
          <span>答案基于校内公开网页与附件检索生成，请以来源原文为准</span>
        </div>
      </div>
    </section>

    <template v-if="drawer">
      <Splitter
        v-model="panelW"
        :min="300"
        :max="560"
        :default-size="400"
        side="right"
        persist-key="njupt_ui_source_w"
      />
      <SourceDrawer v-model="drawer" :sources="drawerSources" :active="activeSource" :width="panelW" />
    </template>
  </div>
</template>
