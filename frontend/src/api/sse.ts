// SSE over fetch + ReadableStream：EventSource 不支持 POST/自定义头，故手写解析。
// 服务端事件格式（sse-starlette）："event: <name>\r\ndata: <json>\r\n\r\n"，另有 ": ping" 注释行。

import { authHeaders } from './http'

export interface SseEvent {
  event: string
  [key: string]: unknown
}

export interface SseOptions {
  signal?: AbortSignal
  onEvent?: (ev: SseEvent) => void
}

async function readSse(res: Response, onEvent?: (ev: SseEvent) => void): Promise<void> {
  if (!res.ok) {
    const raw = await res.text()
    throw new Error(raw.slice(0, 200) || `${res.status} ${res.statusText}`)
  }
  if (!res.body) throw new Error('当前浏览器不支持流式响应')

  const reader = res.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
    let idx = buf.indexOf('\n\n')
    while (idx >= 0) {
      const block = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      dispatch(block, onEvent)
      idx = buf.indexOf('\n\n')
    }
  }
  if (buf.trim()) dispatch(buf, onEvent)
}

export async function postStream(path: string, body: unknown, opts: SseOptions = {}): Promise<void> {
  const res = await fetch(path, {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json', Accept: 'text/event-stream' }),
    body: JSON.stringify(body ?? {}),
    signal: opts.signal,
  })
  return readSse(res, opts.onEvent)
}

export async function getStream(path: string, opts: SseOptions = {}): Promise<void> {
  const res = await fetch(path, {
    headers: authHeaders({ Accept: 'text/event-stream' }),
    signal: opts.signal,
  })
  return readSse(res, opts.onEvent)
}

function dispatch(block: string, onEvent?: (ev: SseEvent) => void): void {
  let name = 'message'
  let data = ''
  for (const line of block.split('\n')) {
    if (line.startsWith(':')) continue
    if (line.startsWith('event:')) name = line.slice(6).trim()
    else if (line.startsWith('data:')) data += line.slice(5).trim()
  }
  if (!data || !onEvent) return
  try {
    const payload = JSON.parse(data)
    onEvent({ ...payload, event: name })
  } catch {
    onEvent({ event: name, text: data })
  }
}
