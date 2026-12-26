import { createRouter, createWebHashHistory } from 'vue-router'
import ChatView from './views/ChatView.vue'
import EvalView from './views/EvalView.vue'
import AdminView from './views/AdminView.vue'
import ApiConfigView from './views/ApiConfigView.vue'
import AboutView from './views/AboutView.vue'

// 用 hash 路由：构建产物由 StaticFiles(html=True) 托管，没有 SPA fallback，
// hash 模式下刷新任意页面都只会请求 "/"，不会 404。
export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', name: 'chat', component: ChatView, meta: { title: '智能问答' } },
    { path: '/eval', name: 'eval', component: EvalView, meta: { title: '测试评估' } },
    { path: '/api-config', name: 'api-config', component: ApiConfigView, meta: { title: '模型与 API' } },
    { path: '/admin', name: 'admin', component: AdminView, meta: { title: '数据与索引' } },
    { path: '/about', name: 'about', component: AboutView, meta: { title: '关于' } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

const SITE_TITLE = '南京邮电大学校园信息问答'

router.afterEach((to) => {
  const t = (to.meta.title as string) || ''
  document.title = t ? `${t} · ${SITE_TITLE}` : SITE_TITLE
})
