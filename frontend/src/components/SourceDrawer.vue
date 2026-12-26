<script setup lang="ts">
import type { Source } from '../api/types'

const props = withDefaults(defineProps<{ sources: Source[]; active: number; width?: number }>(), {
  width: 400,
})
const visible = defineModel<boolean>({ default: false })

function linkOf(s: Source): string {
  if (s.url) return s.url
  if (s.local_path) return `/api/sources/open?id=${encodeURIComponent(s.local_path)}`
  return '#'
}

function hostOf(s: Source): string {
  const u = s.url || ''
  if (!u) return ''
  try {
    return new URL(u).host
  } catch {
    return ''
  }
}
</script>

<template>
  <aside
    v-if="visible"
    class="source-panel"
    :style="{ width: `${props.width}px` }"
    aria-label="引用来源"
  >
    <header class="source-head">
      <div class="source-head-text">
        <h3>引用来源</h3>
        <span class="muted small">共 {{ sources.length }} 条，点击正文编号可定位</span>
      </div>
      <button class="icon-btn" type="button" aria-label="关闭来源面板" title="关闭" @click="visible = false">
        ✕
      </button>
    </header>
    <el-scrollbar class="source-body">
      <div v-if="!sources.length" class="empty-tip">该回答没有可引用的来源</div>
      <ol v-else class="source-list">
        <li
          v-for="(s, i) in sources"
          :key="s.id ?? i"
          :class="{ active: active === i + 1 }"
          :id="`src-${i + 1}`"
        >
          <div class="s-title">
            <span class="s-num">{{ i + 1 }}</span>
            <span>{{ s.title || s.local_path || s.url || `来源 ${s.id}` }}</span>
          </div>
          <div class="s-meta">
            <el-tag v-if="s.category" size="small" type="info" effect="plain">{{ s.category }}</el-tag>
            <el-tag v-if="s.is_file" size="small" type="warning" effect="plain">附件</el-tag>
            <span v-if="s.score" class="muted small">相关度 {{ Number(s.score).toFixed(3) }}</span>
          </div>
          <div v-if="hostOf(s)" class="s-host muted small">{{ hostOf(s) }}</div>
          <a class="s-link" :href="linkOf(s)" target="_blank" rel="noopener">
            {{ s.url || (s.local_path ? '打开本地附件' : '') }}
          </a>
        </li>
      </ol>
    </el-scrollbar>
  </aside>
</template>

<style scoped>
.source-panel {
  flex: none;
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--surface);
  border-left: 1px solid var(--line);
}
.source-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  height: 48px;
  padding: 0 12px 0 16px;
  border-bottom: 1px solid var(--line);
}
.source-head-text { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.source-head h3 { margin: 0; font-size: 13px; font-weight: 600; white-space: nowrap; }
.source-head .small { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.source-body { flex: 1; min-height: 0; }
.source-body :deep(.el-scrollbar__view) { padding: 12px 14px 16px; }
</style>
