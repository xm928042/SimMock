/**
 * 数据银行操作表单纯函数守卫（统一入口 Task 6）。
 *
 * planCaptureMerge / needsOverwriteConfirm / captureMergeNote 从
 * ai-sql-panel.test.mts 第 5、6 组逐条迁移（25 条），旧文件 Task 12 才删。
 * 迁移不得改变任何一条判据：同名跳过、非法名、global. 前缀不冲突、
 * 空 SQL 不确认、同文不确认，都是这里承重的那几条。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/bank-op-form-apply.test.mts
 */
import {
  captureMergeNote,
  needsOverwriteConfirm,
  planCaptureMerge,
} from '../src/utils/bankOpFormApply.ts'

let fails = 0
let pass = 0

function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) {
    console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`)
    fails++
  } else {
    pass++
    console.log(`✓ ${label}`)
  }
}
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

// ---- 1) 覆盖确认判据（9 条，逐条迁自旧守卫第 5 组）----
{
  yes(needsOverwriteConfirm('SELECT 1', 'SELECT 2'), '1.1 已有非空 SQL 且不同 → 弹确认')
  yes(!needsOverwriteConfirm('', 'SELECT 2'), '1.2 编辑器空 → 不弹')
  yes(!needsOverwriteConfirm('   \n ', 'SELECT 2'), '1.3 只有空白 → 不弹（视作空）')
  yes(!needsOverwriteConfirm(null, 'SELECT 2'), '1.4 null → 不弹')
  yes(!needsOverwriteConfirm(undefined, 'SELECT 2'), '1.5 undefined → 不弹')
  yes(!needsOverwriteConfirm('SELECT 2', 'SELECT 2'), '1.6 同文 → 不弹（不教用户多点一次）')
  yes(!needsOverwriteConfirm('  SELECT 2  ', 'SELECT 2'), '1.7 仅首尾空白差异 → 不弹')
  yes(needsOverwriteConfirm('SELECT 2', 'SELECT 2;'), '1.8 差一个分号也要弹（内容确实变了）')
  yes(needsOverwriteConfirm('SELECT 2', 'SELECT 2 /* 改 */'), '1.9 注释差异算变化')
}

// ---- 2) 捕获建议合并（16 条，逐条迁自旧守卫第 6 组）----
{
  const sug = (list: unknown[]) => list
  const p = planCaptureMerge([{ var: 'token' }], sug([{ var: 'user_id', path: '$.rows[0].id' }]))
  eq(p.added, 1, '2.1 不同名 → 加')
  eq(p.skipped, 0, '2.2 无跳过')
  eq(p.rows[0].action, 'add', '2.3 行动作 = add')
  eq(captureMergeNote(p), '已回填 1 个变量', '2.4 提示只报加了几条')

  const c = planCaptureMerge([{ var: 'token' }], sug([{ var: 'token', path: '$.x' }, { var: 'sid', path: '$.y' }]))
  eq(c.added, 1, '2.5 同名跳过、无冲突的照加')
  eq(c.conflictNames, ['token'], '2.6 冲突名字被点名')
  eq(captureMergeNote(c), '已回填 1 个变量；同名未覆盖：token', '2.7 提示必须点名跳过了谁')

  eq(planCaptureMerge([{ var: 'token' }], sug([{ var: ' token ', path: '$.x' }])).rows[0].action,
    'conflict', '2.8 判重前 trim（表格里名字常有空格）')
  eq(planCaptureMerge([{ var: 'Token' }], sug([{ var: 'token', path: '$.x' }])).rows[0].action,
    'add', '2.9 大小写不同不算冲突（两个变量）')
  eq(planCaptureMerge([{ var: 'global.token' }], sug([{ var: 'token', path: '$.x' }])).rows[0].action,
    'add', '2.10 global. 前缀不同不算冲突（两个变量）')
  eq(planCaptureMerge([], sug([{ var: 'a', path: '$.a' }, { var: 'a', path: '$.b' }])).rows.map((r) => r.action),
    ['add', 'conflict'], '2.11 建议内部自己重名：先到先得，后一条跳过')
  eq(planCaptureMerge([], sug([{ var: '1bad', path: '$.a' }, { var: 'has space', path: '$.b' }])).invalidNames,
    ['1bad', 'has space'], '2.12 非法名逐个点名（字母开头、仅字母数字下划线）')
  eq(planCaptureMerge([], sug([null, 'x', {}, { var: 'ok', path: '$.ok' }])).malformed, 3, '2.13 脏数据条数单独计')
  const allConflict = planCaptureMerge([{ var: 'token' }, { var: 'sid' }], sug([
    { var: 'token', path: '$.x' }, { var: 'sid', path: '$.y' },
  ]))
  eq(allConflict.added, 0, '2.14 全部同名 → 一条都不加')
  eq(captureMergeNote(allConflict), '同名未覆盖：token、sid', '2.15 一条都没加时也必须说清跳过了谁')
  eq(captureMergeNote(planCaptureMerge([], [])), '', '2.16 什么都没有 → 空串（不弹无内容提示）')
}

// ---- 3) 迁移后的边界（spec 矩阵之外）----
{
  eq(planCaptureMerge(null, null).rows, [], '3.1 existing=null + suggestions=null → 空计划')
  eq(planCaptureMerge(undefined, undefined).added, 0, '3.2 双 undefined → 0 条')
  eq(planCaptureMerge([{ var: null }, { var: '  ' }],
    [{ var: 'x', path: '$.x' }]).rows[0].action, 'add',
    '3.3 existing 里空名不占冲突位')
  eq(planCaptureMerge([], [{ var: ' ok ', path: ' $.p ' }]).rows[0],
    { var: 'ok', path: '$.p', action: 'add' }, '3.4 建议逐字段 trim 后再判合法')
  yes(!needsOverwriteConfirm('\t\n', ''), '3.5 纯空白 current + 空 incoming → 不弹')
  yes(needsOverwriteConfirm('SELECT 1', ''), '3.6 已有 SQL + 空 incoming → 仍弹（会清空）')
  eq(captureMergeNote(planCaptureMerge([], [null, 42, [], { var: 'a' }])),
    '4 条建议格式不合法已跳过', '3.7 全部脏数据 → malformed 计数进提示')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
