<script setup lang="ts">
import type { Source } from '../api/types'

defineProps<{ sources: Source[]; active: number }>()
const visible = defineModel<boolean>({ default: false })

function linkOf(s: Source): string {
  if (s.url) return s.url
  if (s.local_path) return `/api/sources/open?id=${encodeURIComponent(s.local_path)}`
  return '#'
}
</script>

<template>
  <el-drawer v-model="visible" title="引用来源" size="440px">
    <div v-if="!sources.length" class="empty-tip">该回答没有可引用的来源</div>
    <ol class="source-list">
      <li v-for="(s, i) in sources" :key="s.id ?? i" :class="{ active: active === i + 1 }" :id="`src-${i + 1}`">
        <div class="s-title">{{ i + 1 }}. {{ s.title || s.local_path || s.url || `来源 ${s.id}` }}</div>
        <div class="s-meta">
          <el-tag v-if="s.category" size="small" type="info" effect="plain">{{ s.category }}</el-tag>
          <span v-if="s.score" class="muted small">相关度 {{ s.score.toFixed(3) }}</span>
          <el-tag v-if="s.is_file" size="small" type="warning" effect="plain">附件</el-tag>
        </div>
        <a class="s-link" :href="linkOf(s)" target="_blank" rel="noopener">
          {{ s.url || (s.local_path ? '打开本地附件' : '') }}
        </a>
      </li>
    </ol>
  </el-drawer>
</template>
