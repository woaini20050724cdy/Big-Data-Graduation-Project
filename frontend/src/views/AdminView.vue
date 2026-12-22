<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { http, postJSON } from '../api/http'
import type { Job, UsageRow } from '../api/types'
import { useJobStore } from '../stores/jobs'
import { useHealthStore } from '../stores/health'

const jobs = useJobStore()
const health = useHealthStore()

const form = reactive({ kind: 'index', max_pages: 200 })
const kinds = [
  { value: 'index', label: '重建索引（切分 + 向量化）', pages: false },
  { value: 'crawl', label: '全站采集（门户 + 各学院）', pages: true },
  { value: 'targeted', label: '定向补采（限额抓取）', pages: true },
  { value: 'admission', label: '招生专栏补采', pages: false },
  { value: 'audit', label: '数据审计（覆盖度报告）', pages: false },
]
const current = computed(() => kinds.find((k) => k.value === form.kind))
const indexInfo = ref<Record<string, unknown> | null>(null)
const usage = ref<UsageRow[]>([])
const recent = ref<Job[]>([])
const logBox = ref<HTMLElement | null>(null)

async function refreshStatus(): Promise<void> {
  try {
    indexInfo.value = await http<Record<string, unknown>>('/api/admin/index')
    const u = await http<{ snapshot: UsageRow[] }>('/api/admin/usage')
    usage.value = u.snapshot || []
    recent.value = await http<Job[]>('/api/admin/jobs?limit=10')
    await health.refresh()
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

async function start(): Promise<void> {
  try {
    const out = await postJSON<{ job_id: string }>('/api/admin/jobs', {
      kind: form.kind,
      max_pages: current.value?.pages ? form.max_pages : null,
    })
    ElMessage.success('任务已启动')
    await jobs.watch(out.job_id)
    await refreshStatus()
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

async function stop(): Promise<void> {
  if (!jobs.job) return
  try {
    await http(`/api/admin/jobs/${encodeURIComponent(jobs.job.id)}/stop`, { method: 'POST' })
    ElMessage.success('已请求停止')
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

watch(
  () => jobs.logs.length,
  async () => {
    await Promise.resolve()
    const el = logBox.value
    if (el) el.scrollTop = el.scrollHeight
  },
)

watch(
  () => jobs.job?.status,
  (s) => {
    if (s && ['succeeded', 'failed', 'cancelled'].includes(s)) refreshStatus()
  },
)

onMounted(refreshStatus)
</script>

<template>
  <div class="page">
    <div class="card">
      <div class="card-head">
        <h2>数据与索引</h2>
        <span class="muted small">长任务在独立子进程执行，问答仍可继续（建索引完成后自动热替换）</span>
      </div>
      <div class="row">
        <el-select v-model="form.kind" size="small" style="width: 260px">
          <el-option v-for="k in kinds" :key="k.value" :label="k.label" :value="k.value" />
        </el-select>
        <template v-if="current?.pages">
          <label>最大页数</label>
          <el-input-number v-model="form.max_pages" :min="1" :max="200000" size="small" />
        </template>
        <span class="spacer" />
        <el-button v-if="!jobs.running" type="primary" @click="start">开始</el-button>
        <el-button v-else type="danger" plain @click="stop">停止</el-button>
      </div>
      <el-progress
        v-if="jobs.job"
        :percentage="Math.round(jobs.job.progress || 0)"
        :status="jobs.job.status === 'failed' ? 'exception' : undefined"
        style="margin-top: 12px"
      />
      <p v-if="jobs.job" class="muted small" style="margin: 6px 0 0">
        任务 {{ jobs.job.id }} · {{ jobs.job.status }}
        <span v-if="jobs.job.error"> · {{ jobs.job.error }}</span>
      </p>
      <pre ref="logBox" class="job-log">{{ jobs.logs.length ? jobs.logs.join('\n') : '（任务日志将在这里实时输出）' }}</pre>
    </div>

    <div class="grid">
      <div class="card">
        <div class="card-head">
          <h2>索引状态</h2>
          <span class="spacer" />
          <el-button size="small" @click="refreshStatus">刷新</el-button>
        </div>
        <ul class="kv">
          <li><span>就绪</span><b>{{ indexInfo?.ready ? '是' : '否' }}</b></li>
          <li><span>条数</span><b>{{ indexInfo?.index_size ?? '—' }}</b></li>
          <li><span>版本</span><b>{{ indexInfo?.index_version || '—' }}</b></li>
          <li><span>稠密检索</span><b>{{ indexInfo?.dense_ok ? '可用' : '已降级 BM25' }}</b></li>
          <li><span>缓存命中</span><b>{{ (health.data?.cache?.hits ?? 0) }} / {{ (health.data?.cache?.misses ?? 0) }}</b></li>
          <li v-if="indexInfo?.error"><span>错误</span><b class="err">{{ indexInfo.error }}</b></li>
        </ul>
      </div>

      <div class="card">
        <div class="card-head"><h2>免费额度用量</h2></div>
        <el-table :data="usage" size="small" height="200">
          <el-table-column prop="profile" label="档位" min-width="140" />
          <el-table-column prop="day" label="日期" width="110" />
          <el-table-column prop="calls" label="调用" width="70" />
          <el-table-column label="tokens" width="110">
            <template #default="{ row }">{{ row.prompt_tokens + row.completion_tokens }}</template>
          </el-table-column>
        </el-table>
        <p v-if="!usage.length" class="muted small">暂无 API 调用记录</p>
      </div>
    </div>

    <div class="card">
      <div class="card-head"><h2>最近任务</h2></div>
      <el-table :data="recent" size="small">
        <el-table-column prop="id" label="任务" min-width="220" />
        <el-table-column prop="kind" label="类型" width="100" />
        <el-table-column prop="status" label="状态" width="100" />
        <el-table-column prop="started_at" label="开始" width="160" />
        <el-table-column prop="finished_at" label="结束" width="160" />
      </el-table>
    </div>
  </div>
</template>

<style scoped>
.page { max-width: 1120px; margin: 0 auto; padding: 20px 20px 40px; display: flex; flex-direction: column; gap: 16px; }
.card { background: #fff; border: 1px solid var(--line); border-radius: 10px; padding: 14px 16px; }
.card-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.card-head h2 { font-size: 14px; margin: 0; }
.card-head .spacer { flex: 1; }
.row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 13px; }
.row .spacer { flex: 1; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }
.job-log {
  margin: 10px 0 0;
  padding: 10px;
  height: 220px;
  overflow: auto;
  background: #0f172a;
  color: #d6e2ea;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-all;
}
.kv { list-style: none; margin: 0; padding: 0; font-size: 13px; }
.kv li { display: flex; justify-content: space-between; padding: 5px 0; border-bottom: 1px dashed var(--line); }
.kv li:last-child { border-bottom: none; }
.kv .err { color: #b42318; font-weight: 400; }
</style>
