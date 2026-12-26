export interface Source {
  id: number
  title: string
  url: string
  local_path: string
  is_file: boolean
  score: number
  category: string
}

export interface Latency {
  retrieval_ms: number
  first_token_ms: number
  decode_ms: number
  total_ms: number
}

export interface DoneMeta {
  turn_id?: string
  conversation_id?: string
  insufficient?: boolean
  faithful?: boolean
  extractive?: boolean
  cached?: boolean
  intent?: string
  backend?: string
  latency?: Latency
}

export type MsgStatus = 'streaming' | 'done' | 'error' | 'cancelled'

export interface ChatMsg {
  role: 'user' | 'bot'
  text: string
  status: MsgStatus
  stage?: 'retrieval' | 'generation'
  sources: Source[]
  meta?: DoneMeta
  error?: string
  question?: string
  turnId?: string
}

export interface Conversation {
  id: string
  title: string
  created_at: string
  updated_at: string
  turn_count: number
  status: string
}

export interface Turn {
  id: string
  conversation_id: string
  seq: number
  question: string
  answer: string
  sources: Source[]
  insufficient: boolean
  faithful: boolean
  extractive: boolean
  elapsed_ms: number | null
  retrieval_ms?: number | null
  first_token_ms?: number | null
  decode_ms?: number | null
  backend?: string | null
  status: string
  error: string | null
  created_at: string
}

export interface HealthChainItem {
  name: string
  kind: string
  model: string
  rpm: number
  rpd: number
  quota_left: number
  free_tokens: number
  exhausted: boolean
  available: boolean
  last_error: string
}

export interface Health {
  status: string
  index_size: number
  index_version: string
  dense_ok: boolean
  index_error: string | null
  index_building?: boolean
  index_building_info?: {
    source?: string
    script?: string
    started_at?: string
    progress?: string | number
    job_id?: string
  }
  backend: { mode: string; backend: string; chain: HealthChainItem[] }
  cache: { size: number; hits: number; misses: number }
  warnings: string[]
}

export interface EvalMetrics {
  verdict?: 'OK' | 'GAP' | 'WRONG' | string
  keypoint_cov?: number | null
  num_match?: number | null
  source_hit?: boolean | null
  source_basis?: 'cited' | 'all' | null
  cited?: number[]
  refused?: boolean
  insufficient?: boolean
  cached?: boolean
  top_score?: number
  ctx_recall?: number | null
  ctx_precision?: number | null
  ctx_chunks?: number | null
  ctx_rel?: number | null
  cite_ok?: boolean | null
  cite_total?: number
  cite_invalid?: number
  num_total?: number | null
  num_halluc?: number | null
  halluc_rate?: number | null
  halluc_nums?: string[]
  ttft_ms?: number | null
}

export interface EvalCase {
  seq: number
  question: string
  gold: string
  answer: string
  metrics: EvalMetrics
  elapsed_ms: number | null
  sources?: Source[]
}

export interface EvalRun {
  id: string
  testset: string
  params: Record<string, unknown>
  summary: Record<string, number>
  model: string | null
  index_version: string | null
  status: string
  created_at: string
  finished_at: string | null
}

export interface Job {
  id: string
  kind: string
  status: 'pending' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  progress: number
  params?: Record<string, unknown>
  log_tail?: string
  result?: Record<string, unknown> | null
  error?: string | null
  started_at?: string
  finished_at?: string | null
}

export interface UsageRow {
  profile: string
  day: string
  calls: number
  prompt_tokens: number
  completion_tokens: number
}


export interface CrawlProfile {
  id: string
  name: string
  description?: string
  keywords: string[]
  hosts: string[]
  seed_urls?: string[]
  exclude?: string[]
  max_depth?: number
  max_pages?: number
  download_files?: boolean
  priority?: string
}

export interface CrawlRecommended {
  keyword: string
  profile_id?: string
  profile_name?: string
  reason?: string
}

export interface CrawlCandidate {
  url: string
  kind: string
  hits: string[]
  anchor?: string
  score: number
  existing?: boolean
}

export interface CrawlDiscoverResult {
  stats: {
    scanned_pages: number
    page_candidates: number
    file_candidates: number
    selected_pages: number
    selected_files: number
    by_keyword?: Record<string, Record<string, number>>
  }
  keywords: { keyword: string; profile_id?: string }[]
  hosts: string[]
  preview: { pages: CrawlCandidate[]; files: CrawlCandidate[] }
}

export interface CrawlRunSummary {
  run_id: string
  started_at?: string
  finished_at?: string
  elapsed_s?: number
  profiles?: string[]
  keywords?: string[]
  discover_only?: boolean
  pages_ok?: number
  files_ok?: number
  pages_rejected?: number
  files_rejected?: number
  failures?: number
  chunks_before?: number
  chunks_after?: number
  report_md?: string
  error?: string | null
  plan?: { stats?: Record<string, unknown>; keywords?: { keyword: string }[]; profiles?: string[]; hosts?: string[] }
  fetch?: { pages_ok?: number; files_ok?: number; pages_rejected?: number; files_rejected?: number; failures?: unknown[] }
  index?: { ran?: boolean; chunks_before?: number; chunks_after?: number; rc?: number }
  audit?: { ran?: boolean; rc?: number; report?: string }
}

export interface LlmProviderConfig {
  name: string
  label: string
  base_url: string
  base_url_hint: string
  model: string
  model_hint: string
  api_key_set: boolean
  api_key_masked: string
  rpm: number
  rpd: number
  free_tokens: number
}

export interface LlmConfig {
  llm_backend: 'auto' | 'api' | 'local'
  api_chain: string
  api_egress: 'context' | 'question_only'
  providers: Record<string, LlmProviderConfig>
  chain: string[]
  local: { model: string; exists: boolean; n_threads: number; max_tokens: number }
  api_token_configured: boolean
  override_saved: boolean
  health: {
    mode?: string
    backend?: string
    chain?: Array<{
      name: string
      kind?: string
      model?: string
      available?: boolean
      quota_left?: number | null
      free_tokens?: number
      last_error?: string
    }>
  }
}

export interface LlmTestResult {
  ok: boolean
  provider?: string
  model?: string
  latency_ms?: number
  reply?: string
  error?: string
}
