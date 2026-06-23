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

import App from './App.vue'
import router from './router'

const app = createApp(App)

app.use(createPinia())
app.use(router)
app.use(ElementPlus)

app.mount('#app')
