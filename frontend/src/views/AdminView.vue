<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { http, postJSON } from '../api/http'
import type {
  CrawlDiscoverResult,
  CrawlProfile,
  CrawlRecommended,
  CrawlRunSummary,
  Job,
  UsageRow,
} from '../api/types'
import { useJobStore } from '../stores/jobs'
import { useHealthStore } from '../stores/health'
import Splitter from '../components/Splitter.vue'

const jobs = useJobStore()
const health = useHealthStore()

const form = reactive({
  kind: 'index',
  max_pages: 120,
  max_depth: 2,
  download_files: true,
  auto_index: true,
  audit: true,
  discover_only: false,
})
const kinds = [
  { value: 'index', label: '重建索引（切分 + 向量化）', pages: false },
  { value: 'keyword_crawl', label: '定向补采（关键词 / 主题包）', pages: false },
  { value: 'crawl', label: '全站采集（门户 + 各学院）', pages: true },
]
// 历史任务类型的中文名（旧任务记录里可能还有已下线的类型）
const kindLabels: Record<string, string> = {
  crawl: '全站采集',
  keyword_crawl: '定向补采',
  index: '重建索引',
  targeted: '定向补采（旧）',
  admission: '招生补采（旧）',
  audit: '数据审计（旧）',
}
function kindLabel(kind: string): string {
  return kindLabels[kind] || kind
}
const current = computed(() => kinds.find((k) => k.value === form.kind))
const indexInfo = ref<Record<string, unknown> | null>(null)
const usage = ref<UsageRow[]>([])
const recent = ref<Job[]>([])
const logBox = ref<HTMLElement | null>(null)
const formW = ref(460) // 任务表单与日志左右分栏（Splitter 持久化）

// 定向补采（离线关键词 / 主题包）
const profiles = ref<CrawlProfile[]>([])
const recommended = ref<CrawlRecommended[]>([])
const selectedProfiles = ref<string[]>([])
const keywords = ref<string[]>([])
const hosts = ref<string[]>([])
const hostOptions = [
  'jwc.njupt.edu.cn', 'xsc.njupt.edu.cn', 'yzb.njupt.edu.cn', 'zs.njupt.edu.cn',
  'ygb.njupt.edu.cn', 'pg.njupt.edu.cn', 'hqc.njupt.edu.cn', 'bwc.njupt.edu.cn',
  'xxgk.njupt.edu.cn', 'job.njupt.edu.cn', 'gjjl.njupt.edu.cn', '*.njupt.edu.cn',
]
const discovering = ref(false)
const discover = ref<CrawlDiscoverResult | null>(null)
const runId = ref('')
const lastRun = ref<CrawlRunSummary | null>(null)
const runs = ref<CrawlRunSummary[]>([])

const profileKeywords = computed(() => {
  const set = new Set<string>()
  for (const p of profiles.value) {
    if (selectedProfiles.value.includes(p.id)) p.keywords.forEach((k) => set.add(k))
  }
  return Array.from(set)
})
const keywordOptions = computed(() => {
  const set = new Set<string>([...profileKeywords.value, ...keywords.value])
  recommended.value.forEach((r) => set.add(r.keyword))
  return Array.from(set)
})

function addKeyword(kw: string): void {
  if (!keywords.value.includes(kw)) keywords.value = [...keywords.value, kw]
}

async function loadCrawlMeta(): Promise<void> {
  try {
    const out = await http<{ profiles: CrawlProfile[]; recommended: CrawlRecommended[] }>(
      '/api/admin/crawl/profiles',
    )
    profiles.value = out.profiles || []
    recommended.value = out.recommended || []
    runs.value = await http<CrawlRunSummary[]>('/api/admin/crawl/runs?limit=8')
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

async function previewCandidates(): Promise<void> {
  if (!selectedProfiles.value.length && !keywords.value.length) {
    ElMessage.warning('请先选择主题包或输入关键词')
    return
  }
  discovering.value = true
  try {
    discover.value = await postJSON<CrawlDiscoverResult>('/api/admin/crawl/discover', {
      profile_ids: selectedProfiles.value,
      keywords: keywords.value,
      hosts: hosts.value,
      limit: 10,
    })
    if (!discover.value.stats.page_candidates && !discover.value.stats.file_candidates) {
      ElMessage.info('本地链接图里暂未发现新候选（可能已入库，或需先全站采集扩展链接图）')
    }
  } catch (err) {
    ElMessage.error((err as Error).message)
  } finally {
    discovering.value = false
  }
}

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

async function loadRun(run: string): Promise<void> {
  if (!run) return
  try {
    lastRun.value = await http<CrawlRunSummary>(
      `/api/admin/crawl/runs/${encodeURIComponent(run)}`,
    )
    runs.value = await http<CrawlRunSummary[]>('/api/admin/crawl/runs?limit=8')
  } catch {
    // 报告可能尚未写入，忽略
  }
}

async function start(): Promise<void> {
  try {
    let body: Record<string, unknown>
    if (form.kind === 'keyword_crawl') {
      if (!selectedProfiles.value.length && !keywords.value.length) {
        ElMessage.warning('请先选择主题包或输入关键词')
        return
      }
      body = {
        kind: form.kind,
        max_pages: null,
        params: {
          profile_ids: selectedProfiles.value,
          keywords: keywords.value,
          hosts: hosts.value,
          max_pages: form.max_pages,
          max_depth: form.max_depth,
          download_files: form.download_files,
          discover_only: form.discover_only,
          auto_index: form.auto_index && !form.discover_only,
          audit: form.audit && !form.discover_only,
        },
      }
    } else {
      body = {
        kind: form.kind,
        max_pages: current.value?.pages ? form.max_pages : null,
      }
    }
    lastRun.value = null
    const out = await postJSON<{ job_id: string; run_id?: string }>('/api/admin/jobs', body)
    runId.value = out.run_id || ''
    ElMessage.success('任务已启动')
    await jobs.watch(out.job_id)
    if (runId.value) await loadRun(runId.value)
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

onMounted(() => {
  refreshStatus()
  loadCrawlMeta()
})
</script>

<template>
  <div class="page">
    <div class="card">
      <div class="card-head">
        <h2>数据与索引</h2>
        <span class="muted small">长任务在独立子进程执行，问答仍可继续（建索引完成后自动热替换）</span>
      </div>
      <div class="task-split">
        <div class="task-form" :style="{ width: `${formW}px` }">
          <div class="row">
            <el-select v-model="form.kind" size="small" style="flex: 1; min-width: 180px">
              <el-option v-for="k in kinds" :key="k.value" :label="k.label" :value="k.value" />
            </el-select>
            <template v-if="current?.pages">
              <label>最大页数</label>
              <el-input-number v-model="form.max_pages" :min="1" :max="200000" size="small" />
            </template>
            <el-button v-if="!jobs.running" type="primary" size="small" @click="start">开始</el-button>
            <el-button v-else type="danger" plain size="small" @click="stop">停止</el-button>
          </div>

      <div v-if="form.kind === 'keyword_crawl'" class="kw-panel">
        <div class="kw-row">
          <label>主题包</label>
          <el-select
            v-model="selectedProfiles"
            multiple
            collapse-tags
            collapse-tags-tooltip
            placeholder="选择主题包（可多选）"
            size="small"
            style="flex: 1; min-width: 0"
          >
            <el-option
              v-for="p in profiles"
              :key="p.id"
              :label="p.name"
              :value="p.id"
            >
              <span>{{ p.name }}</span>
              <span class="muted small" style="margin-left: 8px">{{ p.description }}</span>
            </el-option>
          </el-select>
        </div>
        <div class="kw-row">
          <label>关键词</label>
          <el-select
            v-model="keywords"
            multiple
            filterable
            allow-create
            default-first-option
            :reserve-keyword="false"
            placeholder="选择推荐词，或输入自定义关键词后回车（如：校车、推免名额）"
            size="small"
            style="flex: 1; min-width: 0"
          >
            <el-option v-for="k in keywordOptions" :key="k" :label="k" :value="k" />
          </el-select>
        </div>
        <div class="kw-row">
          <label>目标站点</label>
          <el-select
            v-model="hosts"
            multiple
            filterable
            allow-create
            default-first-option
            placeholder="留空 = 使用主题包默认站点"
            size="small"
            style="flex: 1; min-width: 0"
          >
            <el-option v-for="h in hostOptions" :key="h" :label="h" :value="h" />
          </el-select>
        </div>
        <div class="kw-row wrap">
          <label>最大页数</label>
          <el-input-number v-model="form.max_pages" :min="1" :max="500" size="small" />
          <label>深度</label>
          <el-input-number v-model="form.max_depth" :min="0" :max="3" size="small" />
          <el-checkbox v-model="form.download_files">下载附件</el-checkbox>
          <el-checkbox v-model="form.auto_index">自动增量建索引</el-checkbox>
          <el-checkbox v-model="form.audit">完成后审计</el-checkbox>
          <el-checkbox v-model="form.discover_only">仅预览候选</el-checkbox>
          <el-button size="small" :loading="discovering" @click="previewCandidates">预览候选</el-button>
        </div>
        <div v-if="recommended.length" class="kw-row">
          <label>缺口推荐</label>
          <div>
            <el-tag
              v-for="r in recommended"
              :key="r.keyword + (r.profile_id || '')"
              size="small"
              class="kw-chip"
              @click="addKeyword(r.keyword)"
            >
              {{ r.keyword }}
            </el-tag>
          </div>
        </div>
        <p class="muted small" style="margin: 4px 0 0">
          定向补采只采 njupt.edu.cn 公开页面：先本地链接图发现候选 → 官网限速抓取 → 空壳/占位拒收 → 增量索引 → 覆盖度审计；不联网作答。
        </p>
      </div>

      <div v-if="discover" class="discover-box">
        <p class="muted small" style="margin: 0 0 6px">
          本地扫描 {{ discover.stats.scanned_pages }} 页；页面候选
          <b>{{ discover.stats.page_candidates }}</b>（计划抓取 {{ discover.stats.selected_pages }}），
          附件候选 <b>{{ discover.stats.file_candidates }}</b>；关键词：
          {{ discover.keywords.map((k) => k.keyword).join('、') || '—' }}
        </p>
        <el-table :data="discover.preview.pages" size="small" max-height="220">
          <el-table-column prop="score" label="分" width="50" />
          <el-table-column label="命中词" width="150">
            <template #default="{ row }">{{ (row.hits || []).join('、') }}</template>
          </el-table-column>
          <el-table-column prop="anchor" label="锚文本" min-width="140" show-overflow-tooltip />
          <el-table-column prop="url" label="URL" min-width="260" show-overflow-tooltip />
        </el-table>
        <el-table
          v-if="discover.preview.files && discover.preview.files.length"
          :data="discover.preview.files"
          size="small"
          max-height="160"
          style="margin-top: 8px"
        >
          <el-table-column label="命中词" width="150">
            <template #default="{ row }">{{ (row.hits || []).join('、') }}</template>
          </el-table-column>
          <el-table-column prop="url" label="附件 URL" min-width="380" show-overflow-tooltip />
        </el-table>
      </div>

        </div>

        <Splitter
          v-model="formW"
          :min="340"
          :max="620"
          :default-size="460"
          side="left"
          persist-key="njupt_ui_admin_form_w"
        />

        <div class="task-log">
          <div class="log-head">
            <span class="muted small">实时日志</span>
            <span class="spacer" />
            <span v-if="jobs.job" class="muted small">
              任务 {{ jobs.job.id }} · {{ jobs.job.status }}
              <template v-if="jobs.job.error"> · {{ jobs.job.error }}</template>
            </span>
          </div>
          <el-progress
            v-if="jobs.job"
            :percentage="Math.round(jobs.job.progress || 0)"
            :status="jobs.job.status === 'failed' ? 'exception' : undefined"
            style="margin-top: 8px"
          />
          <pre ref="logBox" class="job-log">{{ jobs.logs.length ? jobs.logs.join('\n') : '（任务日志将在这里实时输出）' }}</pre>
        </div>
      </div>
    </div>

    <div v-if="lastRun" class="card run-card">
      <div class="card-head">
        <h2>采集结果 {{ lastRun.run_id }}</h2>
        <span class="muted small">
          {{ lastRun.started_at }} → {{ lastRun.finished_at }} · {{ lastRun.elapsed_s }}s
        </span>
        <span class="spacer" />
        <span v-if="lastRun.discover_only" class="muted small">仅预览（未抓取）</span>
      </div>
      <ul class="kv">
        <li>
          <span>主题 / 关键词</span>
          <b>
            {{ (lastRun.profiles || []).join('、') || '自定义' }} ·
            {{ (lastRun.keywords || []).join('、') || '—' }}
          </b>
        </li>
        <li>
          <span>新增页面 / 拒收空壳</span>
          <b>{{ lastRun.fetch?.pages_ok ?? 0 }} / {{ lastRun.fetch?.pages_rejected ?? 0 }}</b>
        </li>
        <li>
          <span>新增附件 / 拒收空壳</span>
          <b>{{ lastRun.fetch?.files_ok ?? 0 }} / {{ lastRun.fetch?.files_rejected ?? 0 }}</b>
        </li>
        <li>
          <span>失败请求</span>
          <b>{{ (lastRun.fetch?.failures || []).length }}</b>
        </li>
        <li v-if="lastRun.index?.ran">
          <span>增量索引</span>
          <b>{{ lastRun.index?.chunks_before }} → {{ lastRun.index?.chunks_after }}</b>
        </li>
        <li v-if="lastRun.audit?.ran">
          <span>覆盖度审计</span>
          <b>{{ lastRun.audit?.rc === 0 ? '完成' : '返回码 ' + lastRun.audit?.rc }}</b>
        </li>
        <li v-if="lastRun.error"><span>错误</span><b class="err">{{ lastRun.error }}</b></li>
      </ul>
      <p v-if="lastRun.report_md" class="muted small" style="margin: 8px 0 0">
        报告：{{ lastRun.report_md }}
      </p>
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
        <el-table-column label="类型" width="120">
          <template #default="{ row }">{{ kindLabel(row.kind) }}</template>
        </el-table-column>
        <el-table-column prop="status" label="状态" width="100" />
        <el-table-column prop="started_at" label="开始" width="160" />
        <el-table-column prop="finished_at" label="结束" width="160" />
      </el-table>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>最近定向补采</h2>
        <span class="spacer" />
        <el-button size="small" @click="loadCrawlMeta">刷新</el-button>
      </div>
      <el-table :data="runs" size="small">
        <el-table-column prop="run_id" label="批次" min-width="180" />
        <el-table-column label="主题 / 关键词" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            {{ (row.profiles || []).join('、') || '自定义' }}
            <span v-if="row.keywords?.length"> · {{ row.keywords.slice(0, 4).join('、') }}</span>
          </template>
        </el-table-column>
        <el-table-column label="页面" width="80">
          <template #default="{ row }">{{ row.pages_ok ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="附件" width="80">
          <template #default="{ row }">{{ row.files_ok ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="隔离" width="80">
          <template #default="{ row }">
            {{ (row.pages_rejected ?? 0) + (row.files_rejected ?? 0) }}
          </template>
        </el-table-column>
        <el-table-column prop="started_at" label="开始" width="160" />
      </el-table>
      <p v-if="!runs.length" class="muted small">暂无定向补采记录</p>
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
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }

/* 任务区：左表单 + 右日志，可拖拽分栏 */
.task-split { display: flex; align-items: stretch; }
.task-form { flex: none; min-width: 0; }
.task-log { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.log-head { display: flex; align-items: center; gap: 8px; min-height: 24px; }
.log-head .spacer { flex: 1; }
.log-head .muted { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.job-log {
  margin: 8px 0 0;
  padding: 10px 12px;
  height: 240px;
  overflow: auto;
  background: #0f172a;
  color: #d6e2ea;
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-all;
}
@media (max-width: 1024px) {
  .task-split { flex-direction: column; }
  .task-form { width: 100% !important; }
  .task-log { width: 100%; margin-top: 8px; }
  .task-split :deep(.splitter) { display: none; }
}
.kv { list-style: none; margin: 0; padding: 0; font-size: 13px; }
.kv li { display: flex; justify-content: space-between; padding: 5px 0; border-bottom: 1px dashed var(--line); }
.kv li:last-child { border-bottom: none; }
.kv .err { color: #b42318; font-weight: 400; }
.kw-panel { margin-top: 10px; padding: 10px 12px; background: #f8fafc; border: 1px solid var(--line); border-radius: 8px; display: flex; flex-direction: column; gap: 8px; }
.kw-row { display: flex; align-items: center; gap: 8px; font-size: 13px; }
.kw-row.wrap { flex-wrap: wrap; }
.kw-row > label { width: 64px; flex: none; color: var(--muted); }
.kw-chip { cursor: pointer; margin: 0 4px 4px 0; }
.discover-box { margin-top: 10px; border-top: 1px dashed var(--line); padding-top: 10px; }
.run-card .kv b { max-width: 70%; text-align: right; }
</style>
