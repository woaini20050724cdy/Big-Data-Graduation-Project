<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, ref } from 'vue'
import { useChatStore } from '../stores/chat'
import type { Conversation } from '../api/types'

const props = withDefaults(defineProps<{ width?: number }>(), { width: 260 })
const chat = useChatStore()
const keyword = ref('')
const manageMode = ref(false)
const selected = ref<Set<string>>(new Set())
const busy = ref(false)

const allSelected = computed(
  () => chat.conversations.length > 0 && chat.conversations.every((c) => selected.value.has(c.id)),
)

async function onSearch(): Promise<void> {
  try {
    await chat.loadConversations()
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

function create(): void {
  chat.newChat()
}

function toggleManage(): void {
  manageMode.value = !manageMode.value
  selected.value = new Set()
}

function toggleSelect(id: string): void {
  const s = new Set(selected.value)
  if (s.has(id)) s.delete(id)
  else s.add(id)
  selected.value = s
}

function toggleAll(): void {
  selected.value = allSelected.value
    ? new Set()
    : new Set(chat.conversations.map((c) => c.id))
}

function onItemClick(c: Conversation): void {
  if (manageMode.value) toggleSelect(c.id)
  else open(c.id)
}

async function rename(c: Conversation): Promise<void> {
  try {
    const { value } = await ElMessageBox.prompt('输入新的会话名称', '重命名会话', {
      inputValue: c.title,
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValidator: (v: string) => (v && v.trim() ? true : '名称不能为空'),
    })
    await chat.renameConversation(c.id, value.trim())
  } catch (err) {
    if (err !== 'cancel' && err !== 'close') ElMessage.error((err as Error).message)
  }
}

async function remove(c: Conversation): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除会话「${c.title || '未命名'}」？该操作不可撤销。`, '删除会话', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await chat.deleteConversation(c.id)
    ElMessage.success('已删除')
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}

async function removeSelected(): Promise<void> {
  const ids = [...selected.value]
  if (!ids.length || busy.value) return
  try {
    await ElMessageBox.confirm(
      `删除选中的 ${ids.length} 个会话？其全部问答记录将一并删除，该操作不可撤销。`,
      '批量删除会话',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    const n = await chat.deleteConversations(ids)
    ElMessage.success(`已删除 ${n} 个会话`)
    selected.value = new Set()
    manageMode.value = false
  } catch (err) {
    ElMessage.error((err as Error).message)
  } finally {
    busy.value = false
  }
}

async function clearAll(): Promise<void> {
  if (!chat.conversations.length || busy.value) return
  try {
    await ElMessageBox.confirm(
      '清空全部会话历史（含已归档会话）？全部问答记录将被删除，该操作不可撤销。',
      '清空全部会话',
      {
        type: 'warning',
        confirmButtonText: '全部清空',
        cancelButtonText: '取消',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    const n = await chat.clearConversations()
    ElMessage.success(`已清空 ${n} 个会话`)
    selected.value = new Set()
    manageMode.value = false
  } catch (err) {
    ElMessage.error((err as Error).message)
  } finally {
    busy.value = false
  }
}

async function open(id: string): Promise<void> {
  try {
    await chat.openConversation(id)
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}
</script>

<template>
  <aside class="conv-sidebar" :style="{ width: `${props.width}px` }">
    <div class="side-top">
      <div class="side-top-row">
        <el-button type="primary" style="flex: 1" @click="create">+ 新建对话</el-button>
        <el-button
          :type="manageMode ? 'info' : 'default'"
          title="批量选择、删除或清空会话历史"
          @click="toggleManage"
        >
          {{ manageMode ? '退出管理' : '批量管理' }}
        </el-button>
      </div>
      <el-input
        v-model="keyword"
        size="small"
        placeholder="搜索会话"
        clearable
        @input="onSearch"
      />
      <div v-if="manageMode" class="side-manage">
        <el-checkbox :model-value="allSelected" @change="toggleAll">全选</el-checkbox>
        <span class="sel-count">已选 {{ selected.size }}</span>
        <el-button
          link
          type="danger"
          size="small"
          :disabled="!selected.size || busy"
          @click="removeSelected"
        >删除所选</el-button>
        <el-button link type="danger" size="small" :disabled="busy" @click="clearAll">
          清空全部
        </el-button>
      </div>
    </div>
    <el-scrollbar class="side-list">
      <div v-if="!chat.conversations.length" class="empty-tip">暂无会话</div>
      <div
        v-for="c in chat.conversations"
        :key="c.id"
        class="conv-item"
        :class="{ active: !manageMode && c.id === chat.currentId, selected: manageMode && selected.has(c.id) }"
        :title="`${c.title || '未命名'}（${c.turn_count} 轮）`"
        @click="onItemClick(c)"
      >
        <el-checkbox
          v-if="manageMode"
          class="conv-check"
          :model-value="selected.has(c.id)"
          @click.stop
          @change="toggleSelect(c.id)"
        />
        <div class="conv-body">
          <div class="conv-title">{{ c.title || '未命名' }}</div>
          <div class="conv-meta">{{ c.turn_count }} 轮</div>
        </div>
        <div v-if="!manageMode" class="conv-ops">
          <el-button link size="small" @click.stop="rename(c)">重命名</el-button>
          <el-button link size="small" type="danger" @click.stop="remove(c)">删除</el-button>
        </div>
      </div>
    </el-scrollbar>
  </aside>
</template>