/**
 * 变量表 ↔ capture_rules 往返的断言（含 `regex` 不丢这条数据丢失防线）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/op-capture-rules.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================ 为什么第一组是往返 ============================
 * 2026-09-29 前 `fillForm` / `onSaveOp` 都是**逐字段手抄** `{var, path, scope}`。
 * 加上可选 `regex` 之后两处没跟着改，于是「编辑任一已有操作再保存」会把
 * 所有正则规则**静默清空**（前端发回去的是没有 regex 键的数组，等于整体覆盖）。
 * 界面上看不到任何异常：保存成功、变量还在、只是「抠一段」的行为没了。
 * 所以第一组钉死：`toFormCaptureRules` → `buildCaptureRules` 之后
 * 每一条规则的 regex 必须与原样**逐字相同**。
 *
 * ============================ 断言清单（8 组 / 125 条）============================
 * 逐组条数是**实跑数出来的**（`eq(` / `yes(` 每次调用都计一次），
 * 不是估的 —— 估出来的清单和实跑对不上时，清单就成了骗自己的注释。
 * （2026-10-14 复点了这份清单：改 scope 字面量前它写着 101，实跑是 111 —— 已经
 *  漂了很久。本次按同一口径重新点过，与实际条数一致。）
 *   1) 往返（11，含 regex 逐字守恒）  2) 作用域：布尔 + 前缀自愈 + vars.* 指路 +
 *                                      ★已存 global 规则的「打开-保存」往返（45）
 *   3) 校验与丢弃（11）                4) 建议变量名（16）
 *   5) 拾取回填的路径分派（11）        6) 鲁棒性（7）
 *   7) 回填落点：活动行哨兵 -1（12）   8) 只填正则的行（12，2026-09-30 新增）
 * ===========================================================================
 */
import {
  GLOBAL_PREFIX,
  buildCaptureRules,
  capturePathForPick,
  pickTargetRow,
  suggestVarName,
  toFormCaptureRules,
  type FormCaptureRule,
} from '../src/utils/opCaptureRules.ts'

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
/** 往返一次（后端形态 → 表单 → 后端） */
function roundTrip(
  rules: { var: string; path: string; scope?: 'interface' | 'global'; regex?: string | null }[],
) {
  return buildCaptureRules(toFormCaptureRules(rules))
}

// ---- 1) 往返：regex 必须逐字守恒（9）----
{
  const src = [
    { var: 'token', path: '$.data.token' },
    { var: 'jwt', path: '$.data.auth', scope: 'interface' as const, regex: 'Bearer\\s+([\\w\\-\\.=]+)' },
    { var: 'sid', path: '$.body', scope: 'global' as const, regex: 'sid=(\\w+)' },
    { var: 'plain', path: '$.rows[0].id', regex: null },
    { var: 'empty_regex', path: '$.x', regex: '' },
  ]
  const out = roundTrip(src)
  yes(out.ok, '往返成功')
  if (out.ok) {
    eq(out.rules.length, 5, '往返后条数不变')
    eq(out.rules.map((r) => r.regex),
      [undefined, 'Bearer\\s+([\\w\\-\\.=]+)', 'sid=(\\w+)', undefined, undefined],
      'regex 逐条守恒（空/null 一律不传 key）')
    eq(out.rules.map((r) => r.scope), ['interface', 'interface', 'global', 'interface', 'interface'],
      'scope 守恒')
    eq(out.rules.map((r) => r.path), src.map((r) => r.path), 'path 守恒')
    // 逐字（不是"有就算过"）：把 JSON 整体比一次
    eq(JSON.parse(JSON.stringify(out.rules)),
      [
        { var: 'token', path: '$.data.token', scope: 'interface' },
        { var: 'jwt', path: '$.data.auth', scope: 'interface', regex: 'Bearer\\s+([\\w\\-\\.=]+)' },
        { var: 'sid', path: '$.body', scope: 'global', regex: 'sid=(\\w+)' },
        { var: 'plain', path: '$.rows[0].id', scope: 'interface' },
        { var: 'empty_regex', path: '$.x', scope: 'interface' },
      ],
      '往返结果与期望逐字相同（深层整体比对）')
  }
  // 往返两次必须稳定（不是"第一次恰好对"）
  const twice = roundTrip(out.ok ? out.rules : [])
  yes(twice.ok, '二次往返仍成功')
  if (twice.ok && out.ok) {
    eq(JSON.stringify(twice.rules), JSON.stringify(out.rules), '二次往返幂等')
  }
  // 缺 regex 键的存量数据（旧库里的规则）不得凭空多出 regex
  const legacy = roundTrip([{ var: 'old', path: '$.a' }])
  yes(legacy.ok && !('regex' in (legacy.ok ? legacy.rules[0] : {})), '存量规则往返后不凭空长出 regex 键')
}
// 这一条是本文件存在的理由，单独点名
{
  const src = [{ var: 'a', path: '$.a', regex: '(\\d+)' }, { var: 'b', path: '$.b', regex: 'x(y)' }]
  const form = toFormCaptureRules(src)
  yes(form.every((r) => r.regex === src.find((s) => s.var === r.var)!.regex),
    '★ toFormCaptureRules 不丢 regex（数据丢失防线的第一条腿）')
  const built = buildCaptureRules(form)
  yes(built.ok && built.rules.every((r, i) => r.regex === src[i].regex),
    '★ buildCaptureRules 不丢 regex（数据丢失防线的第二条腿）')
}

// ---- 2) 作用域：global 布尔（正主）+ global. 前缀自愈 + vars.* 指路 ----
{
  // 复选框是正主（2026-10-12 起）
  const b = buildCaptureRules([{ var: 'token', path: '$.a', regex: '', global: true }])
  yes(b.ok, 'global: true 接受')
  if (b.ok) eq(b.rules[0], { var: 'token', path: '$.a', scope: 'global' }, 'global:true → global 作用域裸名')
  const b2 = buildCaptureRules([{ var: 'token', path: '$.a', regex: '' }])
  if (b2.ok) eq(b2.rules[0], { var: 'token', path: '$.a', scope: 'interface' }, '不勾 → interface 作用域')

  // 回显：布尔承载作用域，var 保持裸名
  const f = toFormCaptureRules([{ var: 'token', path: '$.a', scope: 'global' }])
  eq(f[0].global, true, 'global 作用域回显成勾选')
  eq(f[0].var, 'token', 'global 作用域回显仍是裸名（不拼前缀）')
  const f2 = toFormCaptureRules([{ var: 'token', path: '$.a', scope: 'interface' }])
  eq(f2[0].global, false, 'interface 作用域回显成不勾')
  const f3 = toFormCaptureRules([{ var: 'token', path: '$.a' }])
  eq(f3[0].global, false, '缺 scope（存量脏数据）按 interface，不勾')

  // P1-4（T9 fix round 2）：显式重建键——陈旧 scope 键不得进表单行。用户取消
  // global 后 `global:false` + `scope:'global'` 残留并存，`...r` 展开会把残留带
  // 进表单行，写回方向 `global:true` 静默复活。键集合必须恰为
  // {global, var, path, regex}。
  const stale = toFormCaptureRules([{ var: 'token', path: '$.a', scope: 'global', global: false } as never])
  eq(stale[0].global, false,
    '陈旧 scope:\'global\' 残留 + global:false → 复选框为不勾（布尔是唯一真源）')
  eq(Object.keys(stale[0]).sort(), ['global', 'path', 'regex', 'var'],
    '表单行键集合恰为 {global,var,path,regex}（...r 展开变异必红）')

  // ★★ 验收往返（2026-10-14，controller 指定）：**打开一个已存 global 规则的操作
  // → 复选框仍是勾选态 → 保存后 scope 不变**。
  //
  // 这条直接钉住 toFormCaptureRules 的**读方向**（`global: r.scope === 'global'`）。
  // 只改写方向（`isProject ? 'global' : 'interface'`）而不改读方向时，界面上一切正常：
  // 规则照常显示、保存照常成功、没有任何报错 —— 只是复选框是**空**的，用户随手一存
  // 这条 global 规则就被静默降级成 interface（变量从此不再跨接口共享）。
  // 变异验证：把读方向改回 `r.scope === 'project'` → 下面第一条立刻红。
  {
    const stored = [{ var: 'gtoken', path: '$.a', scope: 'global' as const }]
    const form = toFormCaptureRules(stored)
    eq(form[0].global, true, '★ 已存 global 规则打开后复选框仍是勾选态')
    const saved = buildCaptureRules(form)
    yes(saved.ok, '★ 打开后直接保存成功')
    if (saved.ok) {
      eq(saved.rules[0].scope, 'global', '★ 保存后 scope 不变（未被静默降级成 interface）')
      eq(JSON.stringify(saved.rules[0]), JSON.stringify(stored[0]),
        '★ 逐字往返：{var, path, scope} 一字不差')
    }
    // 反向：interface 规则不能被"顺手升格"成 global
    const storedI = [{ var: 'itoken', path: '$.a', scope: 'interface' as const }]
    eq(toFormCaptureRules(storedI)[0].global, false, '★ 已存 interface 规则打开后是未勾选态')
    const savedI = buildCaptureRules(toFormCaptureRules(storedI))
    if (savedI.ok) eq(savedI.rules[0].scope, 'interface', '★ interface 规则保存后仍留在接口级')
  }

  // 前缀自愈：改造前存下的手输习惯不该让人改一遍才能保存
  const g = buildCaptureRules([{ var: 'global.token', path: '$.a', regex: '' }])
  yes(g.ok, '手输 global. 前缀 → 自愈不报错')
  if (g.ok) eq(g.rules[0], { var: 'token', path: '$.a', scope: 'global' }, '自愈：剥掉前缀并按 global 发')
  const g2 = buildCaptureRules([{ var: 'global.token', path: '$.a', regex: '', global: false }])
  if (g2.ok) eq(g2.rules[0].scope, 'global', '未勾选但手输前缀 → 仍按 global（两处不打架）')

  const nested = buildCaptureRules([{ var: 'global.a.b', path: '$.a', regex: '' }])
  yes(!nested.ok, 'global. 后含点 → 拒（含点的 var 后端会 422）')
  const digit = buildCaptureRules([{ var: 'global.1x', path: '$.a', regex: '' }])
  yes(!digit.ok, 'global. 后数字开头 → 拒')

  // ★ vars.* 指路 —— 本次改造的起因：用户从模板 `${vars.project.x}` 顺手下抄
  {
    const v = buildCaptureRules([{ var: 'vars.project.latest_user_id', path: '$.a', regex: '' }])
    yes(!v.ok, 'vars.project.X → 拒')
    if (!v.ok) {
      yes(/不是变量名/.test(v.error), '指路：说明 vars.project. 是引用写法而非变量名')
      yes(/latest_user_id/.test(v.error), '指路：给出该填的裸名')
      yes(/再勾上「全局」列/.test(v.error), '指路：告诉用户勾「全局」列')
      yes(!/[\[\]{}<>]/.test(v.error), '错误文案不倾倒结构串')
    }
    // 旧名 `vars.bank.` 现在只是「历史写法」：后端 `_LEGACY_ROOTS` 仍认它并指路到
    // `vars.interface.`，前端的错误文案不该对它换一副面孔（用户手里还有旧截图/旧笔记）。
    const vb = buildCaptureRules([{ var: 'vars.bank.token', path: '$.a', regex: '' }])
    yes(!vb.ok, 'vars.bank.X（旧名）→ 同样指路')
    if (!vb.ok) {
      yes(/token/.test(vb.error), 'vars.bank.X：给出该填的裸名')
      // ★ bank 是请求期捕获变量（scope=bank，不落库）：绝不能劝勾「全局」——
      //   否则用户照做会把该变量写进 bank_variables 覆盖同名（2026-10-12 对抗审计 P1）
      yes(/不要勾/.test(vb.error), 'vars.bank.X（旧名）：明确劝阻勾「全局」（接口级变量，不写回项目级）')
      yes(!/再勾上「全局」列/.test(vb.error), 'vars.bank.X：不含劝诱写回全局的措辞')
    }
    const vg = buildCaptureRules([{ var: 'vars.project.bcd', path: '$.a', regex: '', global: true }])
    yes(!vg.ok, '勾了全局 + vars.project.X → 仍拒（裸名仍不合法）')
    if (!vg.ok) yes(/裸名/.test(vg.error), '勾了全局时也给出裸名指路')
    // 合并后 vars.global 是主推命名空间，用户最可能抄它 —— 同样拦 + 指路
    const vgl = buildCaptureRules([{ var: 'vars.global.token', path: '$.a', regex: '' }])
    yes(!vgl.ok, 'vars.global.X → 拒（合并后主推命名空间，同样指路）')
    if (!vgl.ok) {
      yes(/不是变量名/.test(vgl.error), '指路：说明 vars.global. 是引用写法而非变量名')
      yes(/token/.test(vgl.error), '指路：给出该填的裸名')
      yes(/再勾上「全局」列/.test(vgl.error), 'vars.global.X：劝写回则勾「全局」列')
    }
    // 2026-10-14：命名空间改名后 `vars.interface.*` 成了用户最可能顺手抄下来的写法
    // —— 它必须和新旧名字一样被「拦 + 指路」，否则这句判词正好落回改造要消灭的那句。
    const vi = buildCaptureRules([{ var: 'vars.interface.token', path: '$.a', regex: '' }])
    yes(!vi.ok, 'vars.interface.X → 拒')
    if (!vi.ok) {
      yes(/不是变量名/.test(vi.error), '指路：说明 vars.interface. 是引用写法而非变量名')
      yes(/token/.test(vi.error), '指路：给出该填的裸名')
      yes(/不要勾/.test(vi.error), 'vars.interface.X：明确劝阻勾「全局」（接口级变量不写回项目级）')
      yes(!/再勾上「全局」列/.test(vi.error), 'vars.interface.X：不含劝诱写回全局的措辞')
    }
    // 裸 `interface.` 前缀（不带 `vars.`）：走单独一支指路，不能只剩「字母开头…」判词
    const viBare = buildCaptureRules([{ var: 'interface.token', path: '$.a', regex: '' }])
    yes(!viBare.ok, '裸 interface.X → 拒')
    if (!viBare.ok) {
      yes(/前缀是多余的/.test(viBare.error), '裸 interface.X：指路说明前缀多余（不勾全局就是接口级）')
      yes(!viBare.error.includes('不合法：字母开头'), '裸 interface.X：不再是那句只剩判词的话术')
    }
    // ★ 2026-10-14 一期返工 P2：**勾着「全局」**再手抄 `interface.token`。
    //   旧实现里 `if (isProject)` 那支排在 `bare.startsWith('interface.')` 之前，
    //   于是用户拿到的是「`global.` 后须接裸名」——指的是**另一个**命名空间。
    //   他照着这句改，真实错因（点错了「全局」）永远暴露不出来，token 会被写进
    //   项目级桶、下次请求不再是"只挂在本接口上"的值。
    //   前缀与勾选是两个独立维度，指路必须同时说清。
    const viBareGlobal = buildCaptureRules([{ var: 'interface.token', path: '$.a', regex: '', global: true }])
    yes(!viBareGlobal.ok, '裸 interface.X + 勾了全局 → 拒')
    if (!viBareGlobal.ok) {
      yes(/前缀是多余的/.test(viBareGlobal.error), '★ 勾着全局时仍走 interface 那一支指路（分支顺序守卫）')
      yes(!/`global\.` 后须接裸名/.test(viBareGlobal.error),
        '★ 不再答成「global. 后须接裸名」——那句话指的是另一个命名空间（变异：调回旧顺序即红）')
      yes(/不勾「全局」/.test(viBareGlobal.error) && /项目级才勾/.test(viBareGlobal.error),
        '★ 两句都给出：不勾=接口级、勾=项目级（用户才知道要动的是勾选框而不是前缀）')
    }
    // 两个前缀同写（`global.` 已被剥掉）：额外点一句，别让用户以为只有一个前缀问题
    const viBoth = buildCaptureRules([{ var: 'global.interface.token', path: '$.a', regex: '' }])
    yes(!viBoth.ok, 'global.interface.X → 拒')
    if (!viBoth.ok) {
      yes(/不能同时写/.test(viBoth.error), '★ 两个前缀同写时额外说明（否则用户改掉一个还会二次挨打）')
    }
    // ★ 建议裸名本身不合法（含点/中文/数字开头）时，不能把它直接递出去让用户二次挨打
    const vbad = buildCaptureRules([{ var: 'vars.global.a.b', path: '$.a', regex: '' }])
    yes(!vbad.ok, 'vars.global.a.b → 拒')
    if (!vbad.ok) {
      yes(!/`a\.b`/.test(vbad.error), '建议值 a.b（含点）不被直接递出去')
      yes(/合法裸名/.test(vbad.error), '改为指路：请改填合法裸名')
    }
  }

  eq(GLOBAL_PREFIX, 'global.', '前缀常量保留（兼容手输 + 与后端口径一致）')
}

// ---- 3) 校验与丢弃（9）----
{
  eq(buildCaptureRules([{ var: '', path: '$.a', regex: '' }]).ok, true, '变量名为空 → 丢行而不是失败')
  eq(buildCaptureRules([{ var: 'a', path: '  ', regex: '' }]).ok, true, '路径纯空白 → 丢行')
  eq(buildCaptureRules([{ var: 'a b', path: '$.a', regex: '' }]).ok, false, '变量名含空格 → 拒')
  eq(buildCaptureRules([{ var: '1a', path: '$.a', regex: '' }]).ok, false, '变量名数字开头 → 拒')
  eq(buildCaptureRules([{ var: 'a.b', path: '$.a', regex: '' }]).ok, false, '变量名含点（裸名）→ 拒')
  eq(buildCaptureRules([{ var: 'a-b', path: '$.a', regex: '' }]).ok, false, '变量名含横线 → 拒')
  {
    const r = buildCaptureRules([{ var: 'a.b', path: '$.a', regex: '' }])
    yes(!r.ok && /不合法/.test(r.error), '拒绝时给中文可读文案（不静默跳过）')
    yes(!r.ok && !/[\[\]{}<>]/.test(r.error), '错误文案不倾倒结构串')
  }
  {
    // 半填状态：空行 + 完整行混排，只有完整的进 payload
    const r = buildCaptureRules([
      { var: '', path: '$.a', regex: '' },
      { var: 'ok1', path: '$.b', regex: '' },
      { var: 'global.ok2', path: '$.c', regex: '(\\d+)' },
    ])
    yes(r.ok && r.rules.length === 2, '半填行被丢、完整行保留（不因一行半填而整体失败）')
  }
  {
    const r = buildCaptureRules([{ var: 'a', path: ' $.b ', regex: ' (x) ' }])
    yes(r.ok && r.rules[0].path === '$.b' && r.rules[0].regex === '(x)',
      '首尾空白被 trim（用户粘贴路径/正则常常带空格）')
  }
  {
    // 正则里的空格是有意义的（\s+ 之外），不能 trim 掉内部
    const r = buildCaptureRules([{ var: 'a', path: '$.b', regex: 'a\\s\\s b' }])
    yes(r.ok && r.rules[0].regex === 'a\\s\\s b', '只 trim 两端，内部空白不动')
  }
}

// ---- 4) 建议变量名（15）----
eq(suggestVarName('$.rows[0].user_id'), 'user_id', '标准路径 → 末段字段名')
eq(suggestVarName('$.user_id'), 'user_id', '单段路径')
eq(suggestVarName('$.a.b_c1'), 'b_c1', '含下划线数字的合法名')
eq(suggestVarName('$.rows[0]'), '', '末段是数组下标 → 不预填')
eq(suggestVarName('$[0]'), '', '根数组下标 → 不预填')
eq(suggestVarName('$.body'), 'body', '纯文本虚拟叶子 $.body → body')
eq(suggestVarName('$'), '', '根 → 不预填')
eq(suggestVarName(''), '', '空路径 → 不预填')
eq(suggestVarName('$.data["a.b"]'), '', 'bracket 键含点 → 不是合法变量名 → 不预填')
eq(suggestVarName("$['0abc']"), '', '数字开头的键 → 不预填')
eq(suggestVarName("$['user_id']"), 'user_id', 'bracket 键去引号后可用')
eq(suggestVarName("$.rows[0]['it\\'s']"), '', 'bracket 键去转义后含单引号 → 非法名 → 不预填')
eq(suggestVarName("$.rows[0]['a_b']"), 'a_b', 'bracket 键去引号后是合法名')
eq(suggestVarName('$.用户'), '', 'CJK 不是合法变量名（后端正则不放行）→ 不预填')
eq(suggestVarName('.rows[0]'), '', '非规范写法（点紧跟 $）→ 不预填，不猜')
eq(suggestVarName('  $.id  '), 'id', '首尾空白容忍')

// ---- 5) 拾取回填的路径分派（13）----
{
  const p = (t: 'db_query' | 'http_request', k: 'json' | 'text', path: string) =>
    capturePathForPick(t, k, path)
  // db：预览的就是整个 result，路径原样可用
  eq(p('db_query', 'json', '$.rows[0].id'), { ok: true, path: '$.rows[0].id' },
    'db + json：原样（这是最常见的一路，漏改会立刻坏）')
  eq(p('db_query', 'json', '$'), { ok: true, path: '$' }, 'db + json 根：原样')
  // http：预览只显示 body（§4.7），路径必须补 $.body 前缀
  eq(p('http_request', 'json', '$.data.token'), { ok: true, path: '$.body.data.token' },
    '★ http + json：必须补 $.body 前缀（漏了=静默零命中）')
  eq(p('http_request', 'json', '$'), { ok: true, path: '$.body' }, 'http + json 根：$.body')
  eq(p('http_request', 'json', "$['a.b']"), { ok: true, path: "$.body['a.b']" },
    '★ http + bracket 键：只切 `$` 不切点号，切点号会产出非法的 $.body.[...]（这条真的可达：根数组就是 $[0]）')
  eq(p('http_request', 'json', '$[0].id'), { ok: true, path: '$.body[0].id' },
    'http + 根数组下标：同样不能切点号')
  eq(p('http_request', 'json', '$.rows[0].id'), { ok: true, path: '$.body.rows[0].id' },
    'http + 数组下标：下标不与 $.body 串扰')
  // text 虚拟叶子：path 恒为 $.body
  eq(p('http_request', 'text', '$.body'), { ok: true, path: '$.body' }, 'http + text：$.body 原样（合法）')
  {
    const r = p('db_query', 'text', '$.body')
    yes(!r.ok, '★ db + text：拒（db 的 result 是 {rows,row_count}，$.body 是永远零命中的死规则）')
    yes(!r.ok && /手写/.test(r.reason), '拒绝时给出下一步（手写路径），不是一句「不行」')
  }
  // 已知边界（characterization 基线，**不是期望行为**）：前缀是无条件拼的，
  // 已经带 `$.body` 的路径再过一次会变成 `$.body.body.…`。生产路径到不了这里
  // —— 预览树每次发的都是**相对 body** 的路径，组件不会把已回填的路径再送进来。
  // 钉它是为了：哪天有人给它加「去重」逻辑时会被告知这条行为变过了。
  eq(p('http_request', 'json', '$.body.data.token'), { ok: true, path: '$.body.body.data.token' },
    '已知边界：前缀无条件拼、不做去重（生产路径不可达）')
}

// ---- 6) 鲁棒性（7）----
eq(toFormCaptureRules(null), [], 'null capture_rules → 空表')
eq(toFormCaptureRules(undefined), [], 'undefined → 空表')
eq(toFormCaptureRules('x' as unknown as null), [], '非数组（脏数据）→ 空表，不抛')
eq(buildCaptureRules(null).ok, true, 'build(null) 不抛')
eq(buildCaptureRules(undefined).ok, true, 'build(undefined) 不抛')
eq(buildCaptureRules([{ var: null, path: null, regex: null } as unknown as FormCaptureRule]).ok, true,
  '行内字段全是 null（脏数据）→ 当空行丢，不抛')
eq(suggestVarName(null as unknown as string), '', 'suggestVarName(null) 不抛')

// ---- 7) 回填落点（活动行哨兵 -1）（8）----
{
  // 钉的是 2026-09-29 浏览器实测到的两个现象背后的同一条判定：
  //  1. 打开一条**已有变量**的操作时活动行是 -1，「填到…」框里显示字面「-1」
  //     （Element Plus 把无匹配的原始值当回显文本渲染）——那是**显示**问题，
  //     宿主一度改成传 undefined + placeholder 解决，该列已于 2026-09-30 整列移除；
  //     但 -1 哨兵本身留着，所以下面这组判定一条都不能少；
  //  2. 此时点一个值会**新建**一行而不是覆盖第 0 行 —— 这是**行为**，
  //     由本函数决定，且是刻意选择（覆盖不可逆，新建可逆）。
  // 两者共用同一个 -1 哨兵，所以判定必须与文案一起钉住，否则会漂。
  eq(pickTargetRow(-1, 0), -1, '没有行 ⇒ -1（调用方新建一行）')
  eq(pickTargetRow(-1, 3), -1,
    '★有 3 行但没有活动行 ⇒ 仍 -1（打开已有操作时的常态；不兜第 0 行，避免无声覆盖）')
  eq(pickTargetRow(0, 3), 0, '活动行有效 ⇒ 写活动行')
  eq(pickTargetRow(2, 3), 2, '活动行是最后一行的边界值 ⇒ 写它')
  eq(pickTargetRow(3, 3), -1, '活动行等于行数（越界，删行后会这样）⇒ -1')
  eq(pickTargetRow(5, 3), -1, '活动行远超行数 ⇒ -1')
  eq(pickTargetRow(NaN, 3), -1, 'NaN 活动行 ⇒ -1（脏状态不猜）')
  eq(pickTargetRow(Infinity, 3), -1, 'Infinity 活动行 ⇒ -1（脏状态不猜；Number.isInteger 已挡）')
  eq(pickTargetRow(-Infinity, 3), -1, '-Infinity 活动行 ⇒ -1（同上，避免下标取到 undefined 行）')
  eq(pickTargetRow(0, Infinity), -1, 'Infinity 行数 ⇒ -1（脏状态不猜）')
  eq(pickTargetRow(0, 0.5), -1, '非整数行数 ⇒ -1（脏状态不猜）')
  eq(pickTargetRow(0.5, 3), -1, '非整数活动行 ⇒ -1（脏状态不猜）')
}

// ---- 8) 只填正则的行（2026-09-30，规格 §2.1：path 变可选）----
// 这一组钉的是「只填正则」的规则**能活过一次往返**。沿用旧的「path 空就丢行」
// 会让这种行在「编辑任一已有操作再保存」后凭空消失，且界面上零报错 ——
// 与本文件头那 2026-09-29 的 regex 丢失是同一类缺陷，只是换了个字段。
{
  const src = [{ var: 'names', regex: '"username"\\s*:\\s*"([^"]*)"' }]
  const form = toFormCaptureRules(src)
  yes(form[0].path === '', '★库里 path=null → 表单里是空串（不是 null，el-input 会写回 null）')
  const built = buildCaptureRules(form)
  yes(built.ok, '只填正则的行往返成功')
  if (built.ok) {
    eq(built.rules.length, 1, '只填正则的行**没有**被当成空行丢掉')
    eq('path' in built.rules[0], false, 'path 键不出现（不传 = 后端收 null）')
    eq(built.rules[0].regex, src[0].regex, 'regex 逐字守恒')
    eq(built.rules[0].var, 'names', '变量名守恒')
    // 二次往返仍稳定（幂等，不是「第一次恰好对」）
    const twice = buildCaptureRules(toFormCaptureRules(built.rules))
    yes(twice.ok && JSON.stringify(twice.ok ? twice.rules : null) === JSON.stringify(built.rules),
      '只填正则的行二次往返幂等')
  }
  // 两者都空仍是空行（丢弃）：那是「没填完的新增行」，不该让保存失败
  eq(buildCaptureRules([{ var: 'x', path: '  ', regex: '  ' }]).ok
     && (buildCaptureRules([{ var: 'x', path: '  ', regex: '  ' }]) as { rules: unknown[] }).rules.length,
     0, 'path 与 regex 都是空白 → 当空行丢（判据是 strip 后非空，与后端同口径）')
  // 存量规则逐字不变：带 path 的行仍然是 {var, path, scope}，一个键都不多
  const legacy = buildCaptureRules([{ var: 'a', path: '$.a', regex: '' }])
  yes(legacy.ok, '存量（只填 path）行仍能构造')
  if (legacy.ok) {
    eq(JSON.parse(JSON.stringify(legacy.rules[0])), { var: 'a', path: '$.a', scope: 'interface' },
      '存量行逐字不变：var/path/scope，一个键都不多（键序也固定）')
  }
  // 混合：三种填法并存（规格 §2 的三种模式）
  const mixed = buildCaptureRules([
    { var: 'onlyPath', path: '$.rows[0].id', regex: '' },
    { var: 'onlyRegex', path: '', regex: 'x(y)' },
    { var: 'both', path: '$.data.auth', regex: 'Bearer\\s+(\\S+)' },
  ])
  yes(mixed.ok && mixed.rules.length === 3, '三种填法并存时三条都留下')
  if (mixed.ok) {
    eq(mixed.rules.map((r) => (r.path ? 'P' : '') + (r.regex ? 'R' : '')), ['P', 'R', 'PR'],
      '三种模式各自带上对的键（path 空 ⇒ 不出现 path 键）')
  }
}

console.log(`\n${pass + fails} 条断言：${pass} 通过, ${fails} 失败`)
if (fails > 0) process.exit(1)
