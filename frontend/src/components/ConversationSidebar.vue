<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { ref } from 'vue'
import { useChatStore } from '../stores/chat'
import type { Conversation } from '../api/types'

const chat = useChatStore()
const keyword = ref('')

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

async function open(id: string): Promise<void> {
  try {
    await chat.openConversation(id)
  } catch (err) {
    ElMessage.error((err as Error).message)
  }
}
</script>

<template>
  <aside class="conv-sidebar">
    <div class="side-top">
      <el-button type="primary" style="width: 100%" @click="create">+ 新建对话</el-button>
      <el-input
        v-model="keyword"
        size="small"
        placeholder="搜索会话"
        clearable
        @input="onSearch"
      />
    </div>
    <el-scrollbar class="side-list">
      <div v-if="!chat.conversations.length" class="empty-tip">暂无会话</div>
      <div
        v-for="c in chat.conversations"
        :key="c.id"
        class="conv-item"
        :class="{ active: c.id === chat.currentId }"
        :title="`${c.title || '未命名'}（${c.turn_count} 轮）`"
        @click="open(c.id)"
      >
        <div class="conv-title">{{ c.title || '未命名' }}</div>
        <div class="conv-meta">{{ c.turn_count }} 轮</div>
        <div class="conv-ops">
          <el-button link size="small" @click.stop="rename(c)">重命名</el-button>
          <el-button link size="small" type="danger" @click.stop="remove(c)">删除</el-button>
        </div>
      </div>
    </el-scrollbar>
  </aside>
</template>
