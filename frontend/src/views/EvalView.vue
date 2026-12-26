<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { download, http, postJSON } from '../api/http'
import type { EvalCase, EvalRun } from '../api/types'
import { useJobStore } from '../stores/jobs'

const jobs = useJobStore()

const form = reactive({ limit: 50, max_tokens: 160, resume: true })
const runId = ref('')
const rows = ref<EvalCase[]>([])
const summary = ref<Record<string, number>>({})
const history = ref<EvalRun[]>([])
const loading = ref(false)

const answerMetrics = computed(() => {
  const s = summary.value
  return [
    { label: '样本数', value: s.count ?? rows.value.length, hint: '参与评估的题目数' },
    { label: 'OK 率', value: fmt(s.ok_rate), hint: '判定为 OK 的比例（命中要点且无错误）' },
    { label: 'GAP 率', value: fmt(s.gap_rate), hint: '资料确实缺失、如实说明的比例' },
    { label: 'WRONG 率', value: fmt(s.wrong_rate), hint: '答错/该答未答/答非所问的比例' },
    { label: '要点完整率', value: fmt(s.keypoint_cov), hint: `参考答案要点在答案中的覆盖比例（连续分，n=${s.keypoint_n ?? '—'}，不含资料缺口题）` },
    { label: '数字匹配', value: fmt(s.num_match), hint: '数值题关键数字一致比例' },
    { label: '来源命中', value: fmt(s.source_hit), hint: '按答案 [n] 引用的来源判定命中期望来源比例' },
    { label: '数值幻觉率', value: fmt(s.halluc_rate), hint: `答案中无上下文/问题依据的数字占比（n=${s.halluc_n ?? '—'}，含幻觉数字题 ${s.halluc_cases ?? 0} 题、共 ${s.halluc_nums_total ?? 0} 个）` },
  ]
})

const guardMetrics = computed(() => {
  const s = summary.value
  const ttft = s.ttft_p50 ? `${Math.round(s.ttft_p50)} ms` : '—'
  return [
    { label: '上下文召回', value: fmt(s.ctx_recall), hint: `Context Recall：期望要点词进入最终上下文的覆盖比例（n=${s.ctx_n ?? '—'}）` },
    { label: '上下文精确', value: fmt(s.ctx_precision), hint: 'Context Precision：送入生成的上下文中相关块占比（来源命中或含要点词）' },
    { label: '引用编号一致', value: fmt(s.citation_consistency), hint: `答案 [n] 均指向有效来源编号且上下文块编号映射一致（n=${s.citation_n ?? '—'}，越界引用 ${s.cite_invalid_total ?? 0} 次）` },
    { label: 'TTFT P50', value: ttft, hint: `首 token 时延中位数（P95=${s.ttft_p95 ? Math.round(s.ttft_p95) : '—'} ms，n=${s.ttft_n ?? '—'}，仅生成类回答）` },
  ]
})

function fmt(v: number | undefined | null): string {
  if (v === undefined || v === null) return '—'
  return Number(v).toFixed(4)
}

function yn(v: boolean | null | undefined): string {
  if (v === undefined || v === null) return '—'
  return v ? '是' : '否'
}

function verdictType(v: string | undefined): 'success' | 'warning' | 'danger' | 'info' {
  if (v === 'OK') return 'success'
  if (v === 'GAP') return 'warning'
  if (v === 'WRONG') return 'danger'
  return 'info'
}

function verdictLabel(v: string | undefined): string {
  if (v === 'OK' || v === 'GAP' || v === 'WRONG') return v
  return '—'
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
        <span class="muted small">
          测试集：tests/testset.json（50 题）· 判定口径 OK / GAP / WRONG · 逐题落库，可断点续跑
        </span>
      </div>
      <div class="row">
        <label>题数上限</label>
        <el-input-number v-model="form.limit" :min="1" :max="200" size="small" />
        <label>max_tokens</label>
        <el-input-number v-model="form.max_tokens" :min="32" :max="1024" :step="32" size="small" />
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

    <div class="metric-group">
      <div class="metric-group-title">回答质量</div>
      <div class="metrics">
        <div v-for="m in answerMetrics" :key="m.label" class="metric" :title="m.hint">
          <div class="metric-value">{{ m.value }}</div>
          <div class="metric-label">{{ m.label }}</div>
        </div>
      </div>
    </div>

    <div class="metric-group">
      <div class="metric-group-title">
        上下文与引用护栏
        <span class="muted small">
          Context n={{ summary.ctx_n ?? '—' }} · 引用 n={{ summary.citation_n ?? '—' }} · TTFT n={{ summary.ttft_n ?? '—' }}
        </span>
      </div>
      <div class="metrics">
        <div v-for="m in guardMetrics" :key="m.label" class="metric" :title="m.hint">
          <div class="metric-value">{{ m.value }}</div>
          <div class="metric-label">{{ m.label }}</div>
        </div>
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
        <el-table-column label="判定" width="84">
          <template #default="{ row }">
            <el-tag
              v-if="row.metrics?.verdict"
              size="small"
              effect="light"
              :type="verdictType(row.metrics.verdict)"
            >
              {{ verdictLabel(row.metrics.verdict) }}
            </el-tag>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="要点" width="76">
          <template #default="{ row }">{{ fmt(row.metrics?.keypoint_cov) }}</template>
        </el-table-column>
        <el-table-column label="数字" width="76">
          <template #default="{ row }">{{ fmt(row.metrics?.num_match) }}</template>
        </el-table-column>
        <el-table-column label="来源" width="76">
          <template #default="{ row }">
            {{ row.metrics?.source_hit === null || row.metrics?.source_hit === undefined
              ? '—' : row.metrics.source_hit ? '命中' : '未命中' }}
          </template>
        </el-table-column>
        <el-table-column label="上下文召回" width="84">
          <template #default="{ row }">{{ fmt(row.metrics?.ctx_recall) }}</template>
        </el-table-column>
        <el-table-column label="上下文精确" width="84">
          <template #default="{ row }">{{ fmt(row.metrics?.ctx_precision) }}</template>
        </el-table-column>
        <el-table-column label="引用一致" width="76">
          <template #default="{ row }">{{ yn(row.metrics?.cite_ok) }}</template>
        </el-table-column>
        <el-table-column label="幻觉" width="72">
          <template #default="{ row }">
            <span :title="row.metrics?.halluc_nums?.length ? '无依据数字：' + row.metrics.halluc_nums.join('、') : ''">
              {{ row.metrics?.num_total ? `${row.metrics.num_halluc ?? 0}/${row.metrics.num_total}` : '—' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="TTFT" width="76">
          <template #default="{ row }">{{ row.metrics?.ttft_ms ? Math.round(row.metrics.ttft_ms) + 'ms' : '—' }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="80">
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
        <el-table-column label="OK 率" width="90">
          <template #default="{ row }">{{ fmt(row.summary?.ok_rate) }}</template>
        </el-table-column>
        <el-table-column label="GAP" width="80">
          <template #default="{ row }">{{ fmt(row.summary?.gap_rate) }}</template>
        </el-table-column>
        <el-table-column prop="model" label="模型" min-width="150" show-overflow-tooltip />
        <el-table-column prop="created_at" label="时间" width="160" />
        <el-table-column label="操作" width="130">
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
.page { max-width: 1120px; margin: 0 auto; padding: 24px 24px 48px; display: flex; flex-direction: column; gap: 16px; }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 16px 18px; box-shadow: var(--shadow-sm); }
.card-head { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; padding-bottom: 10px; border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.card-head h2 { font-size: 14px; margin: 0; }
.card-head .spacer { flex: 1; }
.row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 13px; }
.row .spacer { flex: 1; }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); gap: 12px; }
.metric-group { display: flex; flex-direction: column; gap: 8px; }
.metric-group-title { font-size: 12px; font-weight: 600; color: var(--muted); display: flex; align-items: baseline; gap: 10px; }
.metric-group-title .muted { font-weight: 400; }
.metric {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 14px 16px;
  box-shadow: var(--shadow-sm);
  transition: box-shadow 0.15s, border-color 0.15s;
}
.metric:hover { border-color: var(--brand-line); box-shadow: var(--shadow-md); }
.metric-value { font-size: 22px; font-weight: 600; color: var(--brand); line-height: 1.25; }
.metric-label { font-size: 12px; color: var(--muted); margin-top: 4px; }
</style>
