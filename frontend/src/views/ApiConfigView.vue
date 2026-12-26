<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { http, postJSON } from '../api/http'
import type { LlmConfig, LlmTestResult } from '../api/types'
import { useHealthStore } from '../stores/health'

const health = useHealthStore()

// 模型与 API 配置（免改 .env，保存后热切换）
type LlmProviderForm = {
  base_url: string
  model: string
  api_key: string
  rpm: number
  rpd: number
  free_tokens: number
  remove_key: boolean
}
const llm = ref<LlmConfig | null>(null)
const llmSaving = ref(false)
const llmTesting = ref('')
const llmForm = reactive({
  llm_backend: 'auto' as LlmConfig['llm_backend'],
  api_chain: 'bailian,openrouter,local',
  api_egress: 'context' as LlmConfig['api_egress'],
  providers: {} as Record<string, LlmProviderForm>,
})

function applyLlmConfig(cfg: LlmConfig): void {
  llmForm.llm_backend = cfg.llm_backend
  llmForm.api_chain = cfg.api_chain
  llmForm.api_egress = cfg.api_egress
  const next: Record<string, LlmProviderForm> = {}
  for (const key of Object.keys(cfg.providers || {})) {
    const p = cfg.providers[key]
    next[key] = {
      base_url: p.base_url,
      model: p.model,
      api_key: '',
      rpm: p.rpm,
      rpd: p.rpd,
      free_tokens: p.free_tokens,
      remove_key: false,
    }
  }
  llmForm.providers = next
  llm.value = cfg
}

async function loadLlmConfig(): Promise<void> {
  try {
    applyLlmConfig(await http<LlmConfig>('/api/admin/llm/config'))
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

async function saveLlmConfig(): Promise<void> {
  llmSaving.value = true
  try {
    const cfg = await http<LlmConfig>('/api/admin/llm/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        llm_backend: llmForm.llm_backend,
        api_chain: llmForm.api_chain,
        api_egress: llmForm.api_egress,
        providers: llmForm.providers,
      }),
    })
    applyLlmConfig(cfg)
    await health.refresh()
    ElMessage.success(`已保存并热切换，当前后端：${cfg.health?.backend || '—'}`)
  } catch (err) {
    ElMessage.error((err as Error).message)
  } finally {
    llmSaving.value = false
  }
}

async function testLlm(name: string): Promise<void> {
  const p = llmForm.providers[name]
  if (!p) return
  llmTesting.value = name
  try {
    const r = await postJSON<LlmTestResult>('/api/admin/llm/test', {
      provider: name,
      base_url: p.base_url,
      model: p.model,
      api_key: p.api_key || undefined,
    })
    if (r.ok) ElMessage.success(`${name} 连通正常（${r.latency_ms}ms，模型 ${r.model}）`)
    else ElMessage.error(`连通失败：${r.error || '未知错误'}`)
  } catch (err) {
    ElMessage.error((err as Error).message)
  } finally {
    llmTesting.value = ''
  }
}

async function resetLlmConfig(): Promise<void> {
  try {
    await http('/api/admin/llm/config', { method: 'DELETE' })
    await loadLlmConfig()
    await health.refresh()
    ElMessage.success('已清除运行时配置，恢复 .env / 环境变量')
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

onMounted(() => {
  loadLlmConfig()
})
</script>

<template>
  <div class="page">
    <div class="card">
      <div class="card-head">
        <h2>模型与 API 配置</h2>
        <span class="muted small">保存后即时热切换（API Key 加密落盘，仅显示掩码；留空表示保持不变）</span>
        <span class="spacer" />
        <el-tag size="small" :type="llm?.health?.backend ? 'success' : 'info'">
          当前：{{ llm?.health?.backend || '—' }}
        </el-tag>
        <el-button size="small" @click="loadLlmConfig">刷新</el-button>
      </div>
      <div class="kw-row wrap">
        <label>生成模式</label>
        <el-select v-model="llmForm.llm_backend" size="small" style="width: 170px">
          <el-option label="auto（API 优先，本地兜底）" value="auto" />
          <el-option label="api（仅 API）" value="api" />
          <el-option label="local（仅本地）" value="local" />
        </el-select>
        <label style="width: auto">降级链</label>
        <el-input
          v-model="llmForm.api_chain"
          size="small"
          style="width: 250px"
          placeholder="bailian,openrouter,custom,local"
        />
        <label style="width: auto">发送内容</label>
        <el-select v-model="llmForm.api_egress" size="small" style="width: 150px">
          <el-option label="问题+检索片段" value="context" />
          <el-option label="仅问题" value="question_only" />
        </el-select>
      </div>
      <div
        v-for="p in llm ? Object.values(llm.providers) : []"
        :key="p.name"
        class="llm-row"
      >
        <div class="llm-title">
          <b>{{ p.label }}</b>
          <span class="muted small">{{ p.name }} · {{ p.base_url_hint }}</span>
          <el-tag
            size="small"
            :type="p.api_key_set ? 'success' : 'info'"
            effect="plain"
            style="margin-left: 6px"
          >
            {{ p.api_key_set ? p.api_key_masked : '未配置 Key' }}
          </el-tag>
        </div>
        <div class="kw-row wrap">
          <label>Base URL</label>
          <el-input
            v-if="llmForm.providers[p.name]"
            v-model="llmForm.providers[p.name].base_url"
            size="small"
            style="width: 320px"
            :placeholder="p.base_url_hint"
          />
          <label style="width: auto">模型</label>
          <el-input
            v-if="llmForm.providers[p.name]"
            v-model="llmForm.providers[p.name].model"
            size="small"
            style="width: 220px"
            :placeholder="p.model_hint"
          />
        </div>
        <div class="kw-row wrap">
          <label>API Key</label>
          <el-input
            v-if="llmForm.providers[p.name]"
            v-model="llmForm.providers[p.name].api_key"
            size="small"
            type="password"
            show-password
            style="width: 320px"
            :placeholder="p.api_key_set ? `已配置 ${p.api_key_masked}（留空保持不变）` : '填写 API Key 后保存'"
          />
          <el-button
            size="small"
            :loading="llmTesting === p.name"
            @click="testLlm(p.name)"
          >
            测试连通
          </el-button>
          <el-checkbox
            v-if="llmForm.providers[p.name] && p.api_key_set"
            v-model="llmForm.providers[p.name].remove_key"
          >
            清除 Key
          </el-checkbox>
        </div>
      </div>
      <div class="row" style="margin-top: 8px">
        <span class="muted small">
          本地兜底：{{ llm?.local?.model || '—' }}（{{ llm?.local?.exists ? '模型已就绪' : '未下载模型' }}）
        </span>
        <span class="spacer" />
        <el-button size="small" type="warning" plain @click="resetLlmConfig">
          恢复 .env 配置
        </el-button>
        <el-button size="small" type="primary" :loading="llmSaving" @click="saveLlmConfig">
          保存并应用
        </el-button>
      </div>
      <p v-if="llm && !llm.api_token_configured" class="llm-warn">
        未设置 NJUPT_API_TOKEN：管理接口对公网开放时可被他人修改配置，部署到公网前请在 .env 中设置强随机 Token。
      </p>
    </div>
  </div>
</template>

<style scoped>
.page { max-width: 1120px; margin: 0 auto; padding: 24px 24px 48px; }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 16px 18px; box-shadow: var(--shadow-sm); }
.card-head { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; padding-bottom: 10px; border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.card-head h2 { font-size: 14px; margin: 0; }
.card-head .spacer { flex: 1; }
.row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 13px; }
.row .spacer { flex: 1; }
.kw-row { display: flex; align-items: center; gap: 8px; font-size: 13px; }
.kw-row.wrap { flex-wrap: wrap; }
.kw-row > label { width: 64px; flex: none; color: var(--muted); }
.llm-row { margin-top: 10px; padding: 10px 12px; background: #f8fafc; border: 1px solid var(--line); border-radius: 8px; display: flex; flex-direction: column; gap: 8px; }
.llm-title { display: flex; align-items: center; gap: 8px; font-size: 13px; flex-wrap: wrap; }
.llm-title .muted { font-weight: 400; }
.llm-warn { margin: 8px 0 0; font-size: 12px; color: #b45309; }
</style>
