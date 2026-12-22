<script setup lang="ts">
import { onMounted } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { useHealthStore } from './stores/health'

const route = useRoute()
const health = useHealthStore()

onMounted(() => health.startPolling())
</script>

<template>
  <div class="app-shell">
    <header class="app-head">
      <div class="brand">
        <img class="logo" src="/logo.png" alt="南京邮电大学校徽" />
        <h1>南京邮电大学校园信息问答</h1>
      </div>
      <nav class="nav">
        <RouterLink to="/" :class="{ on: route.path === '/' }">智能问答</RouterLink>
        <RouterLink to="/eval" :class="{ on: route.path === '/eval' }">测试评估</RouterLink>
        <RouterLink to="/admin" :class="{ on: route.path === '/admin' }">数据与索引</RouterLink>
        <RouterLink to="/about" :class="{ on: route.path === '/about' }">关于</RouterLink>
      </nav>
      <div class="head-right">
        <el-tooltip :content="health.tip" placement="bottom">
          <el-tag :type="health.ok ? 'success' : 'danger'" size="small" effect="light">
            {{ health.label }}
          </el-tag>
        </el-tooltip>
        <span v-if="health.backendName" class="muted small">{{ health.backendName }}</span>
        <a class="docs-link" href="/docs" target="_blank" rel="noopener">API 文档</a>
      </div>
    </header>
    <main class="app-body">
      <RouterView />
    </main>
  </div>
</template>
