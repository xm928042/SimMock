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
import ElementPlus, { ElMessageBox } from 'element-plus'
import 'element-plus/dist/index.css'
// 中文字体走系统（Apple 系 PingFang / 苹方），不再自托管 Inter
// 全局视觉 token（必须在 element-plus 默认样式之后导入，以便覆盖）
import './styles/theme.css'

import App from './App.vue'
import router from './router'
import { useAuthStore } from './stores/auth'
import { applyHtmlLang, elementConfig, i18n } from './locales/index.ts'

const app = createApp(App)

app.use(createPinia())
/* i18n 必须早于 router：路由守卫与页面标题可能在导航时调用 t() */
app.use(i18n)
app.use(router)
/* locale 由 reactive 配置对象持有，切换语言时声明式组件与命令式弹窗一起更新 */
app.use(ElementPlus, elementConfig)
applyHtmlLang()

/**
 * 安全默认：所有 ElMessageBox.confirm 确认弹窗，打开后不自动聚焦确认按钮。
 * 原因：Element Plus 源码写死 autofocus → confirmRef，回车会直接触发"确定/删除"，
 * 批量删除这类危险操作极易误触。关掉自动聚焦后，回车无响应，必须用鼠标点，
 * Esc 照常取消（closeOnPressEscape 默认 true）。
 * 注意：只 patch confirm，不动 prompt（重命名/新建目录的回车确认是正常语义）。
 */
{
  const rawConfirm = ElMessageBox.confirm.bind(ElMessageBox)
  ElMessageBox.confirm = ((message: any, title: any, options: any) =>
    rawConfirm(message, title, { autofocus: false, ...options })) as typeof ElMessageBox.confirm
}

/**
 * v-no-space：输入时直接剥掉空格/制表符/换行等空白字符。
 * 用于新密码类输入框（策略要求不含空格），与 validator 的提交态校验互补：
 * 键盘输入/粘贴进来的空白在 input 事件里即时清除。
 * 注意：仅挂在"设置新密码"的框上；登录框和数据银行密码不挂
 *（存量密码可能含空格，剥掉反而登不上）。
 */
app.directive('no-space', {
  mounted(el: HTMLElement) {
    const input = (el.querySelector('input') || el) as HTMLInputElement
    let composing = false
    input.addEventListener('compositionstart', () => { composing = true })
    input.addEventListener('compositionend', () => { composing = false })
    input.addEventListener('input', () => {
      if (composing) return
      const clean = input.value.replace(/\s/g, '')
      if (clean !== input.value) {
        input.value = clean
        input.dispatchEvent(new Event('input'))
      }
    })
  },
})

// 在路由真正生效前，把已持久化的 token 对应的当前用户信息拉回来。
// 没这一步，刷新后 AppShell 顶栏的「用户管理」入口 v-if 会拿到 undefined，
// 导致管理员看不到这个按钮、点不进去。
const auth = useAuthStore()
if (auth.token) {
  // 不 await：拉用户和首屏并行；失败由 store 内部走 logout
  auth.fetchUser()
}

app.mount('#app')
