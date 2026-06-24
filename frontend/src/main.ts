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
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
// 全局视觉 token（必须在 element-plus 默认样式之后导入，以便覆盖）
import './styles/theme.css'

import App from './App.vue'
import router from './router'

const app = createApp(App)

app.use(createPinia())
app.use(router)
app.use(ElementPlus)

app.mount('#app')
