// 统一 HTTP 封装：X-API-Token 透传、401 交互式补录、错误体 {"code","message","request_id"} 归一

const TOKEN_KEY = 'njupt_token'

export function getToken(): string {
  return localStorage.getItem(TOKEN_KEY) || ''
}

export function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const h: Record<string, string> = { ...extra }
  const t = getToken()
  if (t) h['X-API-Token'] = t
  return h
}

async function describeError(res: Response): Promise<string> {
  const raw = await res.text()
  try {
    const body = JSON.parse(raw)
    return body.message || body.detail || `${res.status}`
  } catch {
    return raw.slice(0, 200) || `${res.status} ${res.statusText}`
  }
}

export async function http<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(
    path,
    { ...init, headers: authHeaders((init.headers as Record<string, string>) || {}) },
  )
  if (res.status === 401 && !getToken()) {
    const input = window.prompt('该服务已开启访问校验，请输入 API Token：')
    if (input && input.trim()) {
      localStorage.setItem(TOKEN_KEY, input.trim())
      return http<T>(path, init)
    }
  }
  if (!res.ok) throw new Error(await describeError(res))
  const ct = res.headers.get('content-type') || ''
  if (ct.includes('application/json')) return (await res.json()) as T
  return (await res.text()) as unknown as T
}

export function postJSON<T>(path: string, body: unknown): Promise<T> {
  return http<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  })
}

/** 带鉴权头下载文件（window.open 无法附加 X-API-Token）。 */
export async function download(path: string, filename: string): Promise<void> {
  const res = await fetch(path, { headers: authHeaders() })
  if (!res.ok) throw new Error((await res.text()).slice(0, 200) || `${res.status}`)
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}
