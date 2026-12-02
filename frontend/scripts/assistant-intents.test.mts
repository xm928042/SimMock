import { isNavigationIntent } from '../src/utils/assistantIntents.ts'
let pass = 0, fail = 0
function yes(value, label) { if (value) { pass++; console.log('✓', label) } else { fail++; console.error('✗', label) } }
for (const text of ['打开审计', '打开项目列表', '跳到设置', '进入用户管理', '去看看审计'])
  yes(isNavigationIntent(text), `确定性导航：${text}`)
for (const text of ['设置怎么配', '这个项目有哪些接口', '前置步骤怎么配', '打开'])
  yes(!isNavigationIntent(text), `不误判导航：${text}`)
// 与后端同规则：动词 + 别名同时出现即导航。这句话后端 plan_capability 也会
// 判成导航 —— 前端不另造一套更聪明的规则（两套规则必然漂移）；生成类请求里
// 提到导航词是后端确定性路由的既有精度限制（读类、无害）。
yes(isNavigationIntent('帮我写一个打开审计的模板'), '与后端同规则：动词+别名即导航')
console.log(`${pass + fail} 条断言：${pass} 通过 / ${fail} 失败`)
if (fail) process.exit(1)
console.log('全部通过')
