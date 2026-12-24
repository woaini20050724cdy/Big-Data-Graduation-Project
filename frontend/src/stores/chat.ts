import { defineStore } from 'pinia'
import { computed, reactive, ref } from 'vue'
import { http, postJSON } from '../api/http'
import { postStream } from '../api/sse'
import type { ChatMsg, Conversation, Turn } from '../api/types'

const CID_KEY = 'njupt_current_cid'

/**
 * 会话 + 消息状态。
 * 流式期间只增量 patch 最后一条消息（text 累加），不做整列表替换。
 */
export const useChatStore = defineStore('chat', () => {
  const conversations = ref<Conversation[]>([])
  const keyword = ref('')
  const currentId = ref<string | null>(localStorage.getItem(CID_KEY) || null)
  const messages = ref<ChatMsg[]>([])
  const streaming = ref(false)
  const loadingTurns = ref(false)
  let controller: AbortController | null = null

  const currentTitle = computed(() => {
    if (!currentId.value) return '新对话'
    return conversations.value.find((c) => c.id === currentId.value)?.title || '对话'
  })

  function setCurrent(id: string | null): void {
    currentId.value = id
    if (id) localStorage.setItem(CID_KEY, id)
    else localStorage.removeItem(CID_KEY)
  }

  async function loadConversations(): Promise<void> {
    const q = keyword.value.trim()
    const suffix = q ? `&q=${encodeURIComponent(q)}` : ''
    conversations.value = await http<Conversation[]>(`/api/conversations?limit=100${suffix}`)
  }

  function newChat(): void {
    stop()
    setCurrent(null)
    messages.value = []
  }

  async function openConversation(id: string): Promise<void> {
    if (streaming.value) stop()
    setCurrent(id)
    loadingTurns.value = true
    try {
      const turns = await http<Turn[]>(`/api/conversations/${encodeURIComponent(id)}/turns`)
      messages.value = turns.flatMap((t) => [
        {
          role: 'user', text: t.question, status: 'done', sources: [], question: t.question,
        } as ChatMsg,
        {
          role: 'bot',
          text: t.answer || '',
          status: t.status === 'cancelled' ? 'cancelled' : t.status === 'failed' ? 'error' : 'done',
          sources: t.sources || [],
          meta: {
            insufficient: t.insufficient,
            faithful: t.faithful,
            extractive: t.extractive,
            latency: {
              retrieval_ms: t.retrieval_ms || 0,
              first_token_ms: t.first_token_ms || 0,
              decode_ms: t.decode_ms || 0,
              total_ms: t.elapsed_ms || 0,
            },
          },
          error: t.error || undefined,
          question: t.question,
          turnId: t.id,
        } as ChatMsg,
      ])
    } finally {
      loadingTurns.value = false
    }
  }

  async function ask(question: string): Promise<void> {
    const q = question.trim()
    if (!q || streaming.value) return

    messages.value.push({ role: 'user', text: q, status: 'done', sources: [], question: q })
    const bot = reactive<ChatMsg>({
      role: 'bot', text: '', status: 'streaming', stage: 'retrieval', sources: [], question: q,
    })
    messages.value.push(bot)

    streaming.value = true
    controller = new AbortController()
    try {
      await postStream(
        '/api/chat/stream',
        { question: q, conversation_id: currentId.value, stream: true },
        {
          signal: controller.signal,
          onEvent: (ev) => {
            switch (ev.event) {
              case 'stage':
                bot.stage = ev.stage as ChatMsg['stage']
                break
              case 'delta':
                bot.text += (ev.text as string) || ''
                break
              case 'sources':
                bot.sources = (ev.sources as ChatMsg['sources']) || []
                break
              case 'done':
                bot.meta = ev as ChatMsg['meta']
                bot.status = 'done'
                bot.stage = undefined
                bot.turnId = ev.turn_id as string
                if (!currentId.value && ev.conversation_id) {
                  setCurrent(ev.conversation_id as string)
                }
                break
              case 'error':
                bot.status = 'error'
                bot.error = (ev.message as string) || '生成失败'
                bot.stage = undefined
                break
            }
          },
        },
      )
      if (bot.status === 'streaming') bot.status = 'done'
    } catch (err) {
      const e = err as Error
      if (e.name === 'AbortError') {
        bot.status = 'cancelled'
        if (!bot.text) bot.text = '（已停止生成）'
      } else {
        bot.status = 'error'
        bot.error = e.message || String(err)
      }
      bot.stage = undefined
    } finally {
      streaming.value = false
      controller = null
      if (currentId.value) loadConversations().catch(() => undefined)
    }
  }

  function stop(): void {
    controller?.abort()
  }

  /** 重试：裁掉该条 bot 回答及其后的消息，用原问题重新提问。 */
  async function retry(msg: ChatMsg): Promise<void> {
    const idx = messages.value.indexOf(msg)
    if (idx < 0 || streaming.value) return
    const question = msg.question || ''
    messages.value = messages.value.slice(0, Math.max(0, idx - 1))
    await ask(question)
  }

  async function renameConversation(id: string, title: string): Promise<void> {
    await http(`/api/conversations/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title }),
    })
    await loadConversations()
  }

  async function deleteConversation(id: string): Promise<void> {
    await http(`/api/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' })
    if (currentId.value === id) newChat()
    await loadConversations()
  }

  /** 批量删除会话；当前会话被删时回到新对话。返回实际删除数。 */
  async function deleteConversations(ids: string[]): Promise<number> {
    if (!ids.length) return 0
    const res = await postJSON<{ ok: boolean; deleted: number }>(
      '/api/conversations/batch-delete', { ids },
    )
    if (currentId.value && ids.includes(currentId.value)) newChat()
    await loadConversations()
    return res.deleted
  }

  /** 清空全部会话历史（后端要求显式 confirm）。返回删除数。 */
  async function clearConversations(): Promise<number> {
    const res = await http<{ ok: boolean; deleted: number }>(
      '/api/conversations?confirm=true', { method: 'DELETE' },
    )
    newChat()
    await loadConversations()
    return res.deleted
  }

  /** 新建空会话并立即选中（用于"新建对话"按钮的显式落库版本）。 */
  async function createConversation(title = '新对话'): Promise<void> {
    const conv = await postJSON<Conversation>('/api/conversations', { title })
    await loadConversations()
    setCurrent(conv.id)
    messages.value = []
  }

  return {
    conversations, keyword, currentId, currentTitle, messages, streaming, loadingTurns,
    loadConversations, newChat, openConversation, ask, stop, retry,
    renameConversation, deleteConversation, deleteConversations, clearConversations,
    createConversation,
  }
})
