<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { postJSON } from '../api/http'
import type { ChatMsg, Source } from '../api/types'
import StageBar from './StageBar.vue'

const props = defineProps<{ msg: ChatMsg; last: boolean }>()
const emit = defineEmits<{
  (e: 'retry', msg: ChatMsg): void
  (e: 'open-sources', payload: { sources: Source[]; active: number }): void
}>()

const rated = ref(0)

async function rate(value: number): Promise<void> {
  if (!props.msg.turnId) return
  try {
    await postJSON('/api/feedback', { turn_id: props.msg.turnId, rating: value, comment: '' })
    rated.value = value
    ElMessage.success('感谢反馈')
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

// 把「[1]」这类角标切成可点击片段，正文其余部分保持纯文本（不走 v-html，避免 XSS）
const parts = computed(() => {
  const out: { type: 'text' | 'cite'; value: string }[] = []
  const text = props.msg.text || ''
  const re = /\[(\d+)\]/g
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push({ type: 'text', value: text.slice(last, m.index) })
    out.push({ type: 'cite', value: m[1] })
    last = m.index + m[0].length
  }
  if (last < text.length) out.push({ type: 'text', value: text.slice(last) })
  return out
})

const lat = computed(() => props.msg.meta?.latency)
const tags = computed(() => {
  const t: { text: string; type: 'info' | 'warning' | 'success' }[] = []
  if (props.msg.meta?.cached) t.push({ text: '缓存命中', type: 'success' })
  if (props.msg.meta?.extractive) t.push({ text: '抽取式', type: 'info' })
  if (props.msg.meta?.insufficient) t.push({ text: '资料不足', type: 'warning' })
  if (props.msg.meta?.faithful === false) t.push({ text: '未通过忠实度', type: 'warning' })
  return t
})

async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.msg.text || '')
    ElMessage.success('已复制答案')
  } catch {
    ElMessage.warning('复制失败，请手动选中文本复制')
  }
}
</script>

<template>
  <div class="msg" :class="msg.role">
    <template v-if="msg.role === 'user'">
      <div class="bubble">{{ msg.text }}</div>
    </template>
    <template v-else>
      <div class="card">
        <StageBar :stage="msg.stage" :status="msg.status" />
        <div class="bot-text">
          <template v-for="(p, i) in parts" :key="i">
            <span v-if="p.type === 'text'">{{ p.value }}</span>
            <span
              v-else
              class="cite"
              @click="emit('open-sources', { sources: msg.sources, active: Number(p.value) })"
            >[{{ p.value }}]</span>
          </template>
        </div>
        <el-alert
          v-if="msg.status === 'error'"
          type="error"
          :closable="false"
          show-icon
          style="margin-top: 8px"
          :title="msg.error || '生成失败'"
        />
        <div class="msg-foot">
          <el-tag v-for="t in tags" :key="t.text" :type="t.type" size="small" effect="plain">
            {{ t.text }}
          </el-tag>
          <template v-if="lat && lat.total_ms">
            <span>总耗时 {{ Math.round(lat.total_ms) }}ms</span>
            <span class="muted">
              检索 {{ Math.round(lat.retrieval_ms) }}ms ·
              首字 {{ Math.round(lat.first_token_ms) }}ms ·
              生成 {{ Math.round(lat.decode_ms) }}ms
            </span>
          </template>
          <span class="spacer" />
          <el-button
            v-if="msg.sources.length"
            link
            size="small"
            @click="emit('open-sources', { sources: msg.sources, active: 0 })"
          >来源 {{ msg.sources.length }}</el-button>
          <el-button v-if="msg.status !== 'streaming'" link size="small" @click="copy">复制</el-button>
          <template v-if="msg.turnId && msg.status === 'done'">
            <el-button link size="small" :type="rated === 1 ? 'success' : undefined" @click="rate(1)">
              有用
            </el-button>
            <el-button link size="small" :type="rated === -1 ? 'danger' : undefined" @click="rate(-1)">
              无用
            </el-button>
          </template>
          <el-button v-if="last && msg.status !== 'streaming'" link size="small" @click="emit('retry', msg)">
            重试
          </el-button>
        </div>
      </div>
    </template>
  </div>
</template>
