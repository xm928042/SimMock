/**
 * 前端入口
 *
 * 顺序：
 *   1. 创建 Vue 实例
 *   2. 装 Pinia（持久化登录状态需要 store）
 *   3. 装 Router（页面间导航）
 *   4. 装 Element Plus（基础 UI 组件库）
 *   5. 挂载到 #app
 */
import 'core-js/stable'
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import zhCn from 'element-plus/dist/locale/zh-cn.mjs'
// Inter 字体自托管（内网/离线可用，替代 Google Fonts 外链）
import '@fontsource/inter/400.css'
import '@fontsource/inter/500.css'
import '@fontsource/inter/600.css'
import '@fontsource/inter/700.css'
// 全局视觉 token（必须在 element-plus 默认样式之后导入，以便覆盖）
import './styles/theme.css'

import App from './App.vue'
import router from './router'
import { useAuthStore } from './stores/auth'

const app = createApp(App)

app.use(createPinia())
app.use(router)
app.use(ElementPlus, { locale: zhCn })

// 在路由真正生效前，把已持久化的 token 对应的当前用户信息拉回来。
// 没这一步，刷新后 AppShell 顶栏的「用户管理」入口 v-if 会拿到 undefined，
// 导致管理员看不到这个按钮、点不进去。
const auth = useAuthStore()
if (auth.token) {
  // 不 await：拉用户和首屏并行；失败由 store 内部走 logout
  auth.fetchUser()
}

app.mount('#app')
