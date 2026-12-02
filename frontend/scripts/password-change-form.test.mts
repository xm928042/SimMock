/**
 * 改密表单抽取守卫（项目 C）。
 *
 * 强制改密（must_change_password）是安全流程：用户首登时任何页面都必须弹
 * 不可关闭的 dialog。表单被抽到共享组件后，这两件事必须同时成立：
 *   ① 组件是唯一实现（AppShell 不再内联 changePassword / rules）；
 *   ② AppShell 的 dialog 仍不可关闭，且仍监听 must_change_password。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const form = readFileSync(`${root}src/components/PasswordChangeForm.vue`, 'utf8')
const shell = readFileSync(`${root}src/components/AppShell.vue`, 'utf8')

console.log('\n== 1) 共享组件 ==')
{
  yes(/defineExpose\(\s*\{\s*submit,\s*loading\s*\}\s*\)/.test(form),
    '★组件暴露 submit + loading（父级 footer 按钮只需一个入口）')
  yes(/emit\('saved'\)/.test(form), '改密成功后发 saved 事件（关窗/刷新用户交给容器）')
  yes(/changePassword\(/.test(form), '组件调用 changePassword API')
  yes(/validatePassword\(/.test(form), '组件复用集中密码策略 validatePassword')
  yes(/PasswordStrength/.test(form), '组件复用既有密码强度条')
  yes(/autocomplete="current-password"/.test(form) && /autocomplete="new-password"/.test(form),
    '三个输入保留 autocomplete 语义')
  yes((form.match(/v-no-space/g) || []).length === 3, '三个输入都挂 v-no-space（空白字符不进密码）')
  /* 重入保护要钉顺序与复位：只查两个子串存在，把 submitting = true 后移到
     校验 await 之后仍会全绿（双提交窗口回归），删复位也全绿（永久锁死）。 */
  const submitStart = form.indexOf('async function submit(')
  const submitSrc = submitStart >= 0 ? form.slice(submitStart, form.indexOf('defineExpose', submitStart)) : ''
  yes(submitSrc.length > 0, '找到 submit() 切片（空切片会让下四条永真）')
  const iReentry = submitSrc.indexOf('if (submitting) return')
  const iFlag = submitSrc.indexOf('submitting = true')
  const iValidate = submitSrc.indexOf('await f.validate()')
  yes(iReentry >= 0 && iFlag >= 0 && iValidate >= 0 && iReentry < iFlag && iFlag < iValidate,
    '★重入标志置位在 if (submitting) return 之后、校验 await 之前（校验期间也挡住）')
  yes(/finally\s*\{\s*submitting = false\s*\}/.test(submitSrc),
    '★外层 finally 复位 submitting（一次失败后仍可重试）')
  yes(/finally\s*\{\s*loading\.value = false\s*\}/.test(submitSrc),
    '★内层 finally 复位 loading（失败后按钮/关闭路径解锁）')
  yes(/prop="old_password"/.test(form) && /prop="new_password"/.test(form) && /prop="confirm_password"/.test(form),
    '三个字段都有校验 prop')
}

console.log('\n== 2) AppShell：只留外壳，不抄第二份 ==')
{
  yes(/<password-change-form/.test(shell), 'AppShell 使用共享组件')
  yes(/pwdFormRef\.value\?\.submit\(\)/.test(shell), '提交走组件的 submit()')
  yes(!/await changePassword\(pwdForm/.test(shell), '★AppShell 不再内联 changePassword 调用')
  yes(!/validatePassword/.test(shell), '★AppShell 不再内联密码规则校验')
  yes(!/pwdForm\s*=\s*reactive/.test(shell), '★AppShell 不再保存一份表单状态')
}

console.log('\n== 3) 强制改密不可关闭 ==')
{
  yes(/:close-on-click-modal="!pwdForced"/.test(shell), '点击遮罩不关闭（强制态）')
  yes(/:close-on-press-escape="!pwdForced"/.test(shell), 'Esc 不关闭（强制态）')
  yes(/:show-close="!pwdForced"/.test(shell), '右上角关闭按钮隐藏（强制态）')
  yes(/v-if="!pwdForced"[^>]*>[^<]*t\('common\.action\.cancel'\)/.test(shell), '强制态没有「取消」按钮')
  yes(/must_change_password/.test(shell) && /immediate:\s*true/.test(shell),
    '★仍监听 must_change_password，首登即弹')
  yes(/function openPwdDialog\(forced = false\)/.test(shell)
    && /pwdForced\.value = forced/.test(shell)
    && /openPwdDialog\(true\)/.test(shell),
    'openPwdDialog(true) 会置强制态（watcher 传 true → pwdForced = forced）')
}

console.log(`\n${pass} 条通过 / ${fails} 条失败`)
if (fails) process.exit(1)
