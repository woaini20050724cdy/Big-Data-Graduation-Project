import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { http } from '../api/http'
import type { Health } from '../api/types'

export const useHealthStore = defineStore('health', () => {
  const data = ref<Health | null>(null)
  const failed = ref(false)
  let timer: number | undefined
  let fastTimer: number | undefined

  const ok = computed(() => !failed.value && data.value?.status === 'ok')
  // 状态着色：正常=绿；降级（API 受限/本地兜底）为 warning；不可用=红；检测中=info
  const tone = computed<'success' | 'warning' | 'danger' | 'info'>(() => {
    if (failed.value) return 'danger'
    if (!data.value) return 'info'
    return data.value.status === 'ok' ? 'success' : 'warning'
  })
  const label = computed(() => {
    if (failed.value) return '服务不可用'
    if (!data.value) return '检测中…'
    return data.value.status === 'ok' ? '服务正常' : '降级运行'
  })
  const backendName = computed(() => data.value?.backend?.backend || '')
  const tip = computed(() => (data.value?.warnings || []).join('；') || '索引与生成后端均正常')
  const indexBuilding = computed(() => !!data.value?.index_building)

  async function refresh(): Promise<void> {
    try {
      data.value = await http<Health>('/api/health')
      failed.value = false
    } catch {
      failed.value = true
    }
    // 索引构建期间加密轮询，构建结束尽快收起提示条
    if (fastTimer) window.clearTimeout(fastTimer)
    fastTimer = undefined
    if (indexBuilding.value) fastTimer = window.setTimeout(refresh, 3000)
  }

  function startPolling(intervalMs = 20000): void {
    refresh()
    if (timer) window.clearInterval(timer)
    timer = window.setInterval(refresh, intervalMs)
  }

  return {
    data, failed, ok, tone, label, backendName, tip, indexBuilding, refresh, startPolling,
  }
})
