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
  backend: { mode: string; backend: string; chain: HealthChainItem[] }
  cache: { size: number; hits: number; misses: number }
  warnings: string[]
}

export interface EvalMetrics {
  exact?: number
  f1?: number
  kw_cov?: number
  num_match?: number | null
  source_hit?: boolean | null
  insufficient?: boolean
  refused?: boolean
  cached?: boolean
  top_score?: number
  norag_f1?: number | null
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

