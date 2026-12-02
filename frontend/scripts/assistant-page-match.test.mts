/**
 * 页面绑定匹配纯函数守卫（统一入口 Task 6，设计 §5）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/assistant-page-match.test.mts
 *
 * 三条判据必须分开钉住，混成一条会互相掩盖：
 *   - 示例编辑器 apply 严格匹配：token 是硬门槛、实体 id 两侧「有值 must 相等」、全空只认 token；
 *   - 数据银行 apply 匹配（Ruling 12）：只认 operation_id（编辑）/ project_id（新建），
 *     datasource_id 不参与，token 只由 bridge 消歧；
 *   - 草稿匹配：只比 project/datasource/operation，token 不要求相等（仅消歧）；
 *   - showsServerConfirm：apply_target='bank_op' 恒 false，其余恒 true。
 * 每条用例单独标号，变异验证靠标号定位「具体哪条红」。
 */
import assert from 'node:assert/strict'
import {
  matchBankOp, matchBankOpForDraft, matchExampleEditor,
  showsServerConfirm, suggestionRows,
} from '../src/utils/assistantPageMatch.ts'

let pass = 0
let fails = 0
function check(label: string, fn: () => void) {
  try {
    fn()
    pass++
    console.log(`✓ ${label}`)
  } catch (e) {
    fails++
    console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`)
  }
}

const editor = {
  kind: 'example_editor', project_id: 1, api_id: 10,
  example_id: 20, page_token: 'tok',
}
const bank = {
  kind: 'bank_op', project_id: 1, datasource_id: 3,
  operation_id: 8, page_token: 'b',
}

// ---- 1) 示例编辑器严格 apply 匹配（7 条，brief Step 1 矩阵）----
check('1.1 完整 id 一致 → true', () =>
  assert.equal(matchExampleEditor(editor, { api_id: 10, example_id: 20 }), true))
check('1.2 api_id 不一致 → false', () =>
  assert.equal(matchExampleEditor(editor, { api_id: 11 }), false))
check('1.3 example_id 不一致 → false', () =>
  assert.equal(matchExampleEditor(editor, { example_id: 21 }), false))
check('1.4 want 空对象 → false', () =>
  assert.equal(matchExampleEditor(editor, {}), false))
check('1.5 provider 有 id、want 只给 token → false', () =>
  assert.equal(matchExampleEditor(editor, { page_token: 'tok' }), false))
check('1.6 两侧 id 全空且 token 相等 → true', () =>
  assert.equal(matchExampleEditor({ ...editor, api_id: null, example_id: null },
    { page_token: 'tok' }), true))
check('1.7 token 不相等 → false', () =>
  assert.equal(matchExampleEditor(editor,
    { api_id: 10, example_id: 20, page_token: 'other' }), false))

// ---- 2) 数据银行操作资源身份匹配（Ruling 12：只认 operation / project / token）----
check('2.1 编辑：operation_id 一致 → true', () =>
  assert.equal(matchBankOp(bank, { operation_id: 8, datasource_id: 3 }), true))
check('2.2 编辑：带上相等 token → true', () =>
  assert.equal(matchBankOp(bank,
    { operation_id: 8, datasource_id: 3, page_token: 'b' }), true))
check('2.3 编辑：带不等 token → true（token 由 bridge 做多实例消歧）', () =>
  assert.equal(matchBankOp(bank,
    { operation_id: 8, datasource_id: 3, page_token: 'x' }), true))
check('2.4 want 新建 vs state 编辑 → false（编辑↔新建互拒）', () =>
  assert.equal(matchBankOp(bank, { operation_id: null, datasource_id: 3 }), false))
check('2.5 新建：两侧 project 相同 → true（datasource 不参与）', () =>
  assert.equal(matchBankOp({ ...bank, operation_id: null, datasource_id: 3 },
    { project_id: 1, operation_id: null, datasource_id: 999 }), true))
check('2.6 新建：两侧 project 不同 → false', () =>
  assert.equal(matchBankOp({ ...bank, operation_id: null },
    { project_id: 2, operation_id: null }), false))
check('2.7 编辑：datasource_id 不同但 operation_id 相同 → true', () =>
  assert.equal(matchBankOp(bank, { datasource_id: 999, operation_id: 8 }), true))
check('2.8 新建：双方缺 project、token 相等 → true', () =>
  assert.equal(matchBankOp({ ...bank, project_id: null, operation_id: null },
    { operation_id: null, page_token: 'b' }), true))
check('2.9 新建：双方缺 project、token 不等 → false（失败关闭）', () =>
  assert.equal(matchBankOp({ ...bank, project_id: null, operation_id: null },
    { operation_id: null, page_token: 'x' }), false))
check('2.10 新建：单侧缺 project、want 无 token → false', () =>
  assert.equal(matchBankOp({ ...bank, operation_id: null },
    { operation_id: null }), false))
check('2.11 编辑：want 显式 project 与 state 不一致 → false', () =>
  assert.equal(matchBankOp(bank, { project_id: 2, operation_id: 8 }), false))
check('2.12 全空 id、无 token → false（失败关闭）', () =>
  assert.equal(matchBankOp({ ...bank, datasource_id: null, operation_id: null }, {}), false))
check('2.13 state 新建 vs want 编辑 → false（反向互拒）', () =>
  assert.equal(matchBankOp({ ...bank, operation_id: null }, { operation_id: 8 }), false))
check('2.14 编辑 vs 编辑不同 operation_id → false', () =>
  assert.equal(matchBankOp(bank, { operation_id: 9 }), false))

// ---- 3) 变量草稿匹配（token 只消歧，不是门槛）----
check('3.1 简写 want（无 project_id）→ true', () =>
  assert.equal(matchBankOpForDraft(bank, { operation_id: 8, datasource_id: 3 }), true))
check('3.2 operation_id 不一致 → false', () =>
  assert.equal(matchBankOpForDraft(bank, { operation_id: 9, datasource_id: 3 }), false))
check('3.3 project_id 不一致 → false', () =>
  assert.equal(matchBankOpForDraft(bank,
    { project_id: 2, datasource_id: 3, operation_id: 8 }), false))
check('3.4 显式给出 token 但不相等 → 仍 true（不要求相等）', () =>
  assert.equal(matchBankOpForDraft(bank,
    { project_id: 1, datasource_id: 3, operation_id: 8, page_token: 'x' }), true))
check('3.5 一侧 operation_id 为 null → false', () =>
  assert.equal(matchBankOpForDraft({ ...bank, operation_id: null },
    { project_id: 1, datasource_id: 3, operation_id: 8 }), false))

// ---- 4) 服务端 apply 按钮显隐 ----
check('4.1 bank_op 表单模式卡 → 不显示', () =>
  assert.equal(showsServerConfirm({ apply_target: 'bank_op' }), false))
check('4.2 bank_op update 卡（operation_id 非空）也不显示', () =>
  assert.equal(showsServerConfirm({ apply_target: 'bank_op', operation_id: 8 }), false))
check('4.3 模板 apply_target 退化 → 显示', () =>
  assert.equal(showsServerConfirm({ apply_target: 'example_editor', example_id: 20 }), true))
check('4.4 经典 C8 卡（无 apply_target）→ 显示', () =>
  assert.equal(showsServerConfirm({ example_id: 20, operation_id: null }), true))
check('4.5 历史卡（example_id=null/operation_id=null）→ 显示', () =>
  assert.equal(showsServerConfirm({ example_id: null, operation_id: null }), true))

// ---- 5) suggestionRows 委托 planCaptureMerge ----
check('5.1 同名冲突 / 非法名 / 可加 / 脏数据 四态顺序', () => {
  const rows = suggestionRows(['token'], [
    { var: 'token', path: '$.x' },
    { var: '1bad', path: '$.y' },
    { var: 'uid', path: '$.z' },
    null,
  ])
  assert.deepEqual(rows.map((r) => r.action), ['conflict', 'invalid', 'add', 'invalid'])
})
check('5.2 空 existing + 空建议 → 空数组', () =>
  assert.deepEqual(suggestionRows([], []), []))

// ---- 6) 边界：null / 空 token / 脏类型（spec 矩阵之外）----
check('6.1 state 为 null → false（不抛错）', () =>
  assert.equal(matchExampleEditor(null, { api_id: 10, example_id: 20 }), false))
check('6.2 want 为 null → false（不抛错）', () =>
  assert.equal(matchBankOp(bank, null), false))
check('6.3 新建：provider 空 token、want 带 token → false', () =>
  assert.equal(matchBankOp({ ...bank, operation_id: null, page_token: '' },
    { operation_id: null, page_token: 'x' }), false))
check('6.4 全空 id 但 want 给空串 token → false', () =>
  assert.equal(matchExampleEditor({ ...editor, api_id: null, example_id: null },
    { page_token: '' }), false))
check('6.5 字符串 operation_id 不等于数字 id → false（失败关闭，不隐式转换）', () =>
  assert.equal(matchBankOp(bank,
    { datasource_id: 3, operation_id: '8' as unknown as number }), false))
check('6.6 undefined token 等同未提供 → true', () =>
  assert.equal(matchExampleEditor(editor,
    { api_id: 10, example_id: 20, page_token: undefined }), true))
check('6.7 草稿匹配：want 缺 datasource_id 而 provider 有值 → false', () =>
  assert.equal(matchBankOpForDraft(bank, { operation_id: 8 }), false))

// ---- 7) F1 严格 apply 跨项目写回（T2 fix round 2）----
check('7.1 F1 want.project_id 与 state 不同、实体 id/token 全一致 → false', () =>
  assert.equal(matchBankOp(bank,
    { project_id: 2, datasource_id: 3, operation_id: 8, page_token: 'b' }), false))
check('7.2 F1 want.project_id 与 state 一致 → true', () =>
  assert.equal(matchBankOp(bank,
    { project_id: 1, datasource_id: 3, operation_id: 8, page_token: 'b' }), true))
check('7.3 F1 want 未给 project_id → 简写兼容仍 true', () =>
  assert.equal(matchBankOp(bank, { datasource_id: 3, operation_id: 8 }), true))
check('7.4 F1 示例编辑器跨项目同样拒绝', () =>
  assert.equal(matchExampleEditor(editor,
    { project_id: 2, api_id: 10, example_id: 20, page_token: 'tok' }), false))
check('7.5 Ruling 12：编辑分支 token 不再顶替 project 判据（不等 token 仍 true）', () =>
  assert.equal(matchBankOp(bank,
    { project_id: 1, datasource_id: 3, operation_id: 8, page_token: 'x' }), true))
check('7.6 Ruling 12：编辑 + state 缺 project_id → true（只有两侧都有值才比较）', () =>
  assert.equal(matchBankOp({ ...bank, project_id: null },
    { project_id: 1, datasource_id: 3, operation_id: 8 }), true))
check('7.7 F1 草稿匹配跨项目仍拒绝（既有判据不变）', () =>
  assert.equal(matchBankOpForDraft(bank,
    { project_id: 2, datasource_id: 3, operation_id: 8 }), false))

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
