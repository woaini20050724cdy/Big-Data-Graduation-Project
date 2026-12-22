<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  stage?: 'retrieval' | 'generation'
  status: string
}>()

const text = computed(() => {
  if (props.status !== 'streaming') {
    if (props.status === 'cancelled') return '已停止生成'
    if (props.status === 'error') return '生成失败'
    return ''
  }
  return props.stage === 'generation' ? '生成中…' : '检索中…'
})
</script>

<template>
  <div v-if="text" class="stage-bar">
    <span v-if="status === 'streaming'" class="stage-dot" />
    <span>{{ text }}</span>
  </div>
</template>
