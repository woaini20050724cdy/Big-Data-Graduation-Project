<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { download, http, postJSON } from '../api/http'
import type { EvalCase, EvalRun } from '../api/types'
import { useJobStore } from '../stores/jobs'

const jobs = useJobStore()

const form = reactive({ limit: 20, max_tokens: 160, comparison: false, resume: true })
const runId = ref('')
const rows = ref<EvalCase[]>([])
const summary = ref<Record<string, number>>({})
const history = ref<EvalRun[]>([])
const loading = ref(false)

const metricCards = computed(() => {
  const s = summary.value
  return [
    { label: '样本数', value: s.count ?? rows.value.length, hint: '参与评估的题目数' },
    { label: '分词 F1', value: fmt(s.f1), hint: '与参考答案的 jieba token F1' },
    { label: '关键词覆盖', value: fmt(s.kw_cov), hint: '参考答案关键词命中比例' },
    { label: '来源命中', value: fmt(s.source_hit), hint: '期望来源进入 Top-K 的比例' },
    { label: '数字匹配', value: fmt(s.num_match), hint: '数值题关键数字一致比例' },
    { label: '信息不足识别', value: fmt(s.insufficient), hint: '负样本正确识别的比例' },
    { label: '无检索对照 F1', value: fmt(s.norag_f1), hint: '仅给问题时模型的 F1（对照）' },
  ]
})

function fmt(v: number | undefined): string {
  if (v === undefined || v === null) return '—'
  return Number(v).toFixed(4)
}

async function loadHistory(): Promise<void> {
  history.value = await http<EvalRun[]>('/api/eval/runs?limit=20')
}

async function openRun(id: string): Promise<void> {
  loading.value = true
  try {
    const data = await http<{ run: EvalRun; cases: EvalCase[] }>(
      `/api/eval/runs/${encodeURIComponent(id)}`,
    )
    runId.value = data.run.id
    rows.value = data.cases
    summary.value = data.run.summary || {}
    jobs.reset()
  } finally {
    loading.value = false
  }
}

async function start(): Promise<void> {
  try {
    const out = await postJSON<{ run_id: string; job_id: string }>('/api/eval/runs', {
      limit: form.limit,
      max_tokens: form.max_tokens,
      comparison: form.comparison,
      resume: form.resume,
    })
    runId.value = out.run_id
    rows.value = []
    summary.value = {}
    ElMessage.success('评估已启动')
    await jobs.watch(out.job_id)
    await loadHistory()
    if (out.run_id) await openRun(out.run_id)
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

async function stop(): Promise<void> {
  if (!runId.value) return
  try {
    await http(`/api/eval/runs/${encodeURIComponent(runId.value)}/stop`, { method: 'POST' })
    ElMessage.success('已请求停止')
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

async function exportXlsx(id: string): Promise<void> {
  try {
    await download(`/api/eval/runs/${encodeURIComponent(id)}/export`, `eval_${id}.xlsx`)
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

const displayRows = computed(() => (jobs.cases.length ? jobs.cases : rows.value))

onMounted(async () => {
  try {
    await loadHistory()
    if (history.value.length) await openRun(history.value[0].id)
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
})
</script>

<template>
  <div class="page">
    <div class="card">
      <div class="card-head">
        <h2>测试评估</h2>
        <span class="muted small">测试集：tests/testset.json · 逐题落库，可断点续跑</span>
      </div>
      <div class="row">
        <label>题数上限</label>
        <el-input-number v-model="form.limit" :min="1" :max="200" size="small" />
        <label>max_tokens</label>
        <el-input-number v-model="form.max_tokens" :min="32" :max="1024" :step="32" size="small" />
        <label>无检索对照</label>
        <el-switch v-model="form.comparison" />
        <label>断点续跑</label>
        <el-switch v-model="form.resume" />
        <span class="spacer" />
        <el-button v-if="!jobs.running" type="primary" @click="start">开始评估</el-button>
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
        <span v-if="jobs.note"> · {{ jobs.note }}</span>
      </p>
    </div>

    <div class="metrics">
      <div v-for="m in metricCards" :key="m.label" class="metric" :title="m.hint">
        <div class="metric-value">{{ m.value }}</div>
        <div class="metric-label">{{ m.label }}</div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>逐题结果</h2>
        <span class="spacer" />
        <el-button v-if="runId" size="small" @click="exportXlsx(runId)">导出 Excel</el-button>
      </div>
      <el-table :data="displayRows" size="small" height="360" v-loading="loading">
        <el-table-column prop="seq" label="#" width="52" />
        <el-table-column prop="question" label="问题" min-width="200" show-overflow-tooltip />
        <el-table-column prop="answer" label="生成答案" min-width="320" show-overflow-tooltip />
        <el-table-column label="F1" width="80">
          <template #default="{ row }">{{ fmt(row.metrics?.f1) }}</template>
        </el-table-column>
        <el-table-column label="关键词" width="80">
          <template #default="{ row }">{{ fmt(row.metrics?.kw_cov) }}</template>
        </el-table-column>
        <el-table-column label="来源" width="80">
          <template #default="{ row }">
            {{ row.metrics?.source_hit === null || row.metrics?.source_hit === undefined
              ? '—' : row.metrics.source_hit ? '命中' : '未命中' }}
          </template>
        </el-table-column>
        <el-table-column label="耗时" width="90">
          <template #default="{ row }">{{ row.elapsed_ms ? (row.elapsed_ms / 1000).toFixed(1) + 's' : '—' }}</template>
        </el-table-column>
      </el-table>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>历史批次</h2>
        <span class="spacer" />
        <el-button size="small" @click="loadHistory">刷新</el-button>
      </div>
      <el-table :data="history" size="small">
        <el-table-column prop="id" label="批次" min-width="180" />
        <el-table-column prop="status" label="状态" width="100" />
        <el-table-column label="样本" width="70">
          <template #default="{ row }">{{ row.summary?.count ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="F1" width="80">
          <template #default="{ row }">{{ fmt(row.summary?.f1) }}</template>
        </el-table-column>
        <el-table-column prop="model" label="模型" min-width="150" show-overflow-tooltip />
        <el-table-column prop="created_at" label="时间" width="160" />
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button link size="small" @click="openRun(row.id)">查看</el-button>
            <el-button link size="small" @click="exportXlsx(row.id)">导出</el-button>
          </template>
        </el-table-column>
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
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; }
.metric { background: #fff; border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
.metric-value { font-size: 20px; font-weight: 600; color: var(--brand); }
.metric-label { font-size: 12px; color: var(--muted); margin-top: 2px; }
</style>
