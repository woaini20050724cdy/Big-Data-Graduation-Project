import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { getStream } from '../api/sse'
import type { EvalCase, Job } from '../api/types'

/**
 * 长任务状态：订阅 ``/api/admin/jobs/{id}/stream``（GET SSE）。
 * 事件类型：snapshot / update / log / case（评估逐题）/ done。
 */
export const useJobStore = defineStore('job', () => {
  const job = ref<Job | null>(null)
  const logs = ref<string[]>([])
  const cases = ref<EvalCase[]>([])
  const summary = ref<Record<string, number>>({})
  const note = ref('')
  let controller: AbortController | null = null

  const running = computed(
    () => job.value?.status === 'running' || job.value?.status === 'pending',
  )

  function detach(): void {
    controller?.abort()
    controller = null
  }

  function reset(): void {
    detach()
    job.value = null
    logs.value = []
    cases.value = []
    summary.value = {}
    note.value = ''
  }

  async function watch(jobId: string): Promise<void> {
    detach()
    logs.value = []
    cases.value = []
    summary.value = {}
    note.value = ''
    controller = new AbortController()
    try {
      await getStream(`/api/admin/jobs/${encodeURIComponent(jobId)}/stream`, {
        signal: controller.signal,
        onEvent: (ev) => {
          if (ev.type === 'snapshot' || ev.type === 'update' || ev.type === 'done') {
            const j = ev.job as Job | undefined
            if (j) {
              job.value = j
              if (logs.value.length === 0 && j.log_tail) logs.value = j.log_tail.split('\n')
            }
          } else if (ev.type === 'log') {
            logs.value.push(String(ev.line))
            if (logs.value.length > 500) logs.value.splice(0, logs.value.length - 500)
            if (typeof ev.progress === 'number' && job.value) {
              job.value = { ...job.value, progress: ev.progress as number }
            }
          } else if (ev.type === 'case') {
            const c = ev.case as EvalCase | undefined
            if (c) cases.value.push(c)
            if (ev.summary) summary.value = ev.summary as Record<string, number>
          } else if (ev.type === 'progress') {
            if (typeof ev.progress === 'number' && job.value) {
              job.value = { ...job.value, progress: ev.progress as number }
            }
            if (ev.note) note.value = String(ev.note)
          }
        },
      })
    } catch (err) {
      if ((err as Error).name !== 'AbortError') throw err
    }
  }

  return { job, logs, cases, summary, note, running, watch, detach, reset }
})
