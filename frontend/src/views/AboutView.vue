<script setup lang="ts">
import { useHealthStore } from '../stores/health'

const health = useHealthStore()
</script>

<template>
  <div class="page">
    <h2>关于本系统</h2>
    <p>
      本系统面向南京邮电大学校内公开信息，提供基于检索增强生成（RAG）的问答服务：
      先用关键词与向量混合检索定位校内网页/附件原文，再交由大模型在给定资料范围内组织答案，
      并在答案中标注来源编号，便于核对原文。
    </p>

    <h3>数据来源与可答范围</h3>
    <ul>
      <li>数据来自南邮门户、各学院与职能部门公开网页，以及公开可下载的招生简章、培养方案等附件。</li>
      <li>可回答：学校概况、院系专业、招生就业、培养与教务、办事流程等有公开页面支撑的问题。</li>
      <li>不回答：需要登录才能查看的内容、个人隐私、实时性数据（如当日课表/余额）与校内系统内部数据。</li>
    </ul>

    <h3>生成方式</h3>
    <p>
      同一次服务内可能存在多级生成后端（云端大模型 API → 本地小模型 → 原文抽取）。系统按配置顺序自动选择，
      任一级不可用时自动降级；当前生效后端可在页面顶部状态标签中查看。
    </p>

    <h3>数据出网说明</h3>
    <p>
      使用云端大模型时，系统会把「你的问题 + 检索到的公开网页片段」发送给模型服务方用于生成答案；
      不发送会话列表、账号信息等与问答无关的数据。若需完全不出网，可切换到本地生成后端。
    </p>

    <h3>责任边界</h3>
    <p>
      答案由模型基于公开资料生成，可能存在遗漏或表述偏差，最终以学校官方发布为准。
      引用来源中的附件与网页版权归原发布单位所有。
    </p>

    <h3>当前运行状态</h3>
    <ul>
      <li>服务状态：{{ health.label }}</li>
      <li>索引条数：{{ health.data?.index_size ?? '-' }}</li>
      <li>索引版本：{{ health.data?.index_version || '-' }}</li>
      <li>生效后端：{{ health.backendName || '-' }}</li>
      <li>提示：{{ health.tip }}</li>
    </ul>
  </div>
</template>

<style scoped>
.page { max-width: 860px; margin: 0 auto; padding: 28px 24px 48px; font-size: 14px; line-height: 1.8; }
h2 { font-size: 18px; margin: 0 0 12px; }
h3 { font-size: 14px; margin: 22px 0 8px; }
ul { padding-left: 20px; margin: 8px 0; }
p { margin: 8px 0; }
</style>
