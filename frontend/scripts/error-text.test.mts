/**
 * 后端 422 与传输层错误 → 中文人话映射的断言（utils/errorText.ts）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/error-text.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================= 断言清单（11 组 / 166 条）============================
 *   1) 区间类 type（12，★含 422 事故 less_than_equal 与 ge 越界）
 *   2) 缺失 / 类型 / 长度（28）
 *   3) 取值域与多余参数（9，★含多条拼接与超 3 条截断）
 *   4) 我们自己抛的 value_error（17，★不许把英文当成自己人话）
 *   5) 未知 type 走兜底（9，★★本文件的核心：不得出现任何英文引擎原文）
 *   6) 脏数据与容器形态（14）
 *   7) 传输层错误（14，★★超时事故：`timeout of 30000ms exceeded` 曾整句弹出）
 *   8) message_key 链路（33，★★P3 收口：英文界面必须出英文，不是中文 message）
 *   9) 诊断码 → 当前语言（10，★2026-10-30 补：3 个消费点此前零测试）
 *  10) 目录键 vs message_en 的优先级（8）
 *  11) 消费点：告警列表走真源 + 全仓模板无裸 .message（12，★行为断言缺口）
      —— 含 params 形状（数组/Date/嵌套对象）、有键无 params、渲染为空回退
 *
 * 各组条数与下面的 `// ---- N) …（条数）----` 一律对得上，改断言时同步改这两处。
 * 编号在组内连续递增。
 * ===========================================================================
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  detailToUserText,
  fieldNameOf,
  hasKeyInCurrentLocale,
  templateErrorText,
  specificErrorText,
  transportErrorText,
  userFacingErrorText,
  validateIssueText,
} from '../src/utils/errorText.ts'
import { i18n } from '../src/locales/index.ts'

/** 本文件所在目录（scripts/）。用于定位仓库里的后端码表。 */
const HERE = dirname(fileURLToPath(import.meta.url))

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

/** 本文件的一票否决判据：这句话里不得出现英文引擎原文的任何碎片。 */
const ENGINE_FRAGMENTS = [
  'Input should', 'String should', 'Field required', 'Value error',
  'less_than_equal', 'greater_than_equal', 'bool_parsing', 'int_parsing',
  'string_pattern_mismatch', 'too_long', 'too_short', 'missing',
  'Field ', 'valid boolean', 'pattern',
]
function noEngine(text: string, label: string) {
  const hit = ENGINE_FRAGMENTS.find((f) => text.includes(f))
  yes(hit === undefined, `${label}${hit ? `（泄漏了 "${hit}"）` : ''}`)
}

/** 造一条 422 明细。ctx 缺省就不给，省略字段等于不写。 */
const item = (type: string, loc: unknown, msg: string, ctx?: Record<string, unknown>) =>
  (ctx === undefined ? { type, loc, msg } : { type, loc, msg, ctx })

// ---- 1) 区间类 type（12）----
{
  // ★★本次事故的原样：项目列表选「200条/页」而上限是 100 时的 body
  const real = [{
    type: 'less_than_equal',
    loc: ['query', 'page_size'],
    msg: 'Input should be less than or equal to 100',
    input: '200',
    ctx: { le: 100 },
  }]
  eq(detailToUserText(real), '参数不能大于：page_size（100）', '1.1 ★事故原样 → 中文人话（带界 100）')
  noEngine(detailToUserText(real), '1.2 ★事故文案零引擎原文')
  yes(!detailToUserText(real).includes('200'), '1.3 界取的是 ctx 里的 le=100，不是用户传的 200')

  eq(detailToUserText([item('less_than_equal', ['query', 'page_size'], 'x', { le: 200 })]),
    '参数不能大于：page_size（200）', '1.4 上限 200 的越界（修好之后不该再出现）')
  eq(detailToUserText([item('greater_than_equal', ['query', 'page_size'], 'x', { ge: 1 })]),
    '参数不能小于：page_size（1）', '1.5 ge 越界（page=0）')
  eq(detailToUserText([item('greater_than', ['query', 'n'], 'x', { gt: 0 })]),
    '参数必须大于：n（0）', '1.6 gt')
  eq(detailToUserText([item('less_than', ['query', 'n'], 'x', { lt: 10 })]),
    '参数必须小于：n（10）', '1.7 lt')

  // ctx 缺了不许编数字
  eq(detailToUserText([item('less_than_equal', ['query', 'page_size'], 'x')]),
    '参数超出允许范围：page_size', '1.8 le 但 ctx 缺 → 只说方向，不编数字')
  eq(detailToUserText([item('greater_than_equal', ['query', 'page_size'], 'x')]),
    '参数超出允许范围：page_size', '1.9 ge 但 ctx 缺 → 同上')
  eq(detailToUserText([item('greater_than', ['query', 'n'], 'x')]),
    '参数超出允许范围：n', '1.10 gt 但 ctx 缺')
  eq(detailToUserText([item('less_than', ['query', 'n'], 'x')]),
    '参数超出允许范围：n', '1.11 lt 但 ctx 缺')
  eq(detailToUserText([item('less_than_equal', ['query'], 'x', { le: 5 })]),
    '参数不能大于（5）', '1.12 loc 只有容器段 → 不硬凑字段名')
}

// ---- 2) 缺失 / 类型 / 长度（28）----
{
  eq(detailToUserText([item('missing', ['query', 'page_size'], 'Field required')]),
    '缺少必填参数：page_size', '2.1 ★missing 命名到字段')
  eq(detailToUserText([item('missing', ['body', 'name'], 'Field required')]),
    '缺少必填参数：name', '2.2 body 的 missing')
  eq(detailToUserText([item('missing', [], 'Field required')]),
    '缺少必填参数', '2.3 loc 空 → 不带冒号尾巴')

  for (const t of ['int_parsing', 'float_parsing', 'decimal_parsing']) {
    eq(detailToUserText([item(t, ['query', 'page_size'], 'x')]),
      '参数需要填数字：page_size', `2.4 ${t} → 要数字`)
  }
  eq(detailToUserText([item('int_type', ['body', 'count'], 'x')]),
    '参数需要填整数：count', '2.5 int_type → 要整数')
  eq(detailToUserText([item('float_type', ['body', 'ratio'], 'x')]),
    '参数需要填数字：ratio', '2.6 float_type')
  eq(detailToUserText([item('decimal_type', ['body', 'amount'], 'x')]),
    '参数需要填数字：amount', '2.7 decimal_type')
  eq(detailToUserText([item('string_type', ['body', 'name'], 'x')]),
    '参数需要填文本：name', '2.8 string_type → 要文本')
  eq(detailToUserText([item('bool_parsing', ['query', 'is_admin'], 'x')]),
    '参数只能填「true」或「false」：is_admin', '2.9 bool_parsing → 点名取值')
  eq(detailToUserText([item('uuid_type', ['path', 'id'], 'x')]),
    '参数不是合法的编号：id', '2.10 uuid_type')
  eq(detailToUserText([item('uuid_parsing', ['path', 'id'], 'x')]),
    '参数不是合法的编号：id', '2.11 uuid_parsing')
  eq(detailToUserText([item('url_parsing', ['body', 'endpoint'], 'x')]),
    '参数不是合法的链接：endpoint', '2.12 url_parsing')
  eq(detailToUserText([item('url_scheme', ['body', 'endpoint'], 'x')]),
    '链接协议不被允许：endpoint', '2.13 url_scheme')
  eq(detailToUserText([item('json_invalid', ['body'], 'x')]),
    '请求内容不是合法的 JSON', '2.14 json_invalid（不硬凑字段名）')
  for (const t of ['datetime_parsing', 'datetime_type', 'datetime_from_date_parsing']) {
    eq(detailToUserText([item(t, ['query', 'since'], 'x')]),
      '参数不是合法的时间：since', `2.15 ${t}`)
  }
  eq(detailToUserText([item('date_parsing', ['query', 'day'], 'x')]),
    '参数不是合法的日期：day', '2.16 date_parsing')
  eq(detailToUserText([item('date_type', ['query', 'day'], 'x')]),
    '参数不是合法的日期：day', '2.17 date_type')

  eq(detailToUserText([item('too_short', ['body', 'code'], 'x', { min_length: 3 })]),
    '参数至少要：code（3 个字符）', '2.18 too_short 带长度')
  eq(detailToUserText([item('too_long', ['body', 'name'], 'x', { max_length: 100 })]),
    '参数最多要：name（100 个字符）', '2.19 too_long 带长度')
  eq(detailToUserText([item('string_too_short', ['body', 'code'], 'x', { min_length: 3 })]),
    '参数至少要：code（3 个字符）', '2.20 string_too_short（v1 旧名）')
  eq(detailToUserText([item('string_too_long', ['body', 'name'], 'x', { max_length: 100 })]),
    '参数最多要：name（100 个字符）', '2.21 string_too_long（v1 旧名）')
  eq(detailToUserText([item('too_long', ['body', 'name'], 'x')]),
    '参数太长：name', '2.22 too_long 但 ctx 缺')
  eq(detailToUserText([item('too_short', ['body', 'code'], 'x')]),
    '参数太短：code', '2.23 too_short 但 ctx 缺')
  eq(detailToUserText([item('string_pattern_mismatch', ['query', 'view'], 'x', { pattern: '^[a-z]+$' })]),
    '参数格式不对：view', '2.24 string_pattern_mismatch（不把正则贴给用户）')
}

// ---- 3) 取值域与多余参数（9）----
{
  eq(detailToUserText([item('enum', ['body', 'method'], 'x')]),
    '参数取值不在允许范围内：method', '3.1 enum')
  eq(detailToUserText([item('literal_error', ['query', 'view'], 'x')]),
    '参数取值不在允许范围内：view', '3.2 literal_error')
  eq(detailToUserText([item('string_pattern', ['query', 'view'], 'x')]),
    '参数格式不对：view', '3.3 string_pattern（别名）')
  eq(detailToUserText([item('extra_forbidden', ['body', 'zzz'], 'x')]),
    '不支持的参数：zzz', '3.4 extra_forbidden 命名到多余的那个')
  eq(detailToUserText([item('extra_forbidden', ['body'], 'x')]),
    '请求里有多余的参数', '3.5 extra_forbidden 无字段名')

  // 多条拼接：一次请求错了 3 个参数，该一次说清，而不是只弹第一条
  const multi = [
    item('less_than_equal', ['query', 'page_size'], 'x', { le: 200 }),
    item('missing', ['query', 'name'], 'Field required'),
    item('bool_parsing', ['query', 'flag'], 'x'),
  ]
  eq(detailToUserText(multi),
    '参数不能大于：page_size（200）；缺少必填参数：name；参数只能填「true」或「false」：flag',
    '3.6 多条依次拼接（不再只取 detail[0]）')
  noEngine(detailToUserText(multi), '3.7 多条拼接后仍零引擎原文')

  // 超过 3 条：只报条数，别把弹窗撑成一整页（AGENTS.md 无整页倾倒）
  const many = [
    item('missing', ['body', 'a'], 'Field required'),
    item('missing', ['body', 'b'], 'Field required'),
    item('missing', ['body', 'c'], 'Field required'),
    item('missing', ['body', 'd'], 'Field required'),
    item('missing', ['body', 'e'], 'Field required'),
  ]
  const manyText = detailToUserText(many)
  eq(manyText,
    '缺少必填参数：a；缺少必填参数：b；缺少必填参数：c（共 5 项）',
    '3.8 ★超 3 条只报前 3 条 + 总条数（不倾倒）')
  yes(!manyText.includes(':d'), '3.8b 被截掉的第 4 条不出现')
}

// ---- 4) 我们自己抛的 value_error（17）----
{
  // 后端 raise ValueError("正则语法有误") → type=value_error、msg 带框架前缀。
  // 这条是人话，原样留（去掉前缀）：改掉它会连带弄坏三处既有链路的报错文案。
  eq(detailToUserText([item('value_error', ['body', 'regex'], 'Value error, 正则语法有误')]),
    '正则语法有误', '4.1 ★value_error 保留我们自己写的中文（去框架前缀）')
  eq(detailToUserText([item('value_error', ['body', 'x'], '项目编码已存在')]),
    '项目编码已存在', '4.2 没前缀的 value_error 原样')
  eq(detailToUserText([item('assertion_error', ['body', 'x'], 'Value error, 断言不成立')]),
    '断言不成立', '4.3 assertion_error 同 value_error 处理')
  eq(detailToUserText([item('value_error', ['body', 'x'], 'Value error, ')]),
    '参数不合法：x', '4.4 只有前缀 → 当没这句，落到兜底')
  eq(detailToUserText([item('value_error', ['body', 'x'], 123)]),
    '参数不合法：x', '4.5 msg 不是字符串（脏数据）→ 兜底')
  eq(detailToUserText([item('value_error', ['body', 'x'], '')]),
    '参数不合法：x', '4.6 msg 空串 → 兜底')
  eq(detailToUserText([item('value_error', ['body', 'x'], '   ')]),
    '参数不合法：x', '4.7 msg 只有空白 → 兜底')

  // ★兜底这一道闸：万一有人 raise ValueError("Input should be ...")，
  // 那仍是引擎原文，不能借 value_error 的身份混进来
  for (const leaked of [
    'Input should be less than or equal to 100',
    'String should have at most 3 characters',
    'Value error, Input should be a valid integer',
    'Assertion failed, expr: x',
    'expected 1 arguments',
  ]) {
    const t = detailToUserText([item('value_error', ['query', 'page_size'], leaked)])
    eq(t, '参数不合法：page_size', `4.8 ★英文原文借 value_error 也出不去（${leaked.slice(0, 22)}…）`)
    noEngine(t, '4.9 对应文案零引擎原文')
  }
}

// ---- 5) 未知 type 走兜底（9）----
{
  // ★★本文件的核心：映射表没收录的 type，绝不把 msg 透出去。
  // 下次谁在后端加个 ge= / gt= / 什么新约束，泄漏也止在这一层。
  eq(detailToUserText([item('way_of_the_future', ['query', 'page_size'], 'Some new constraint failed')]),
    '参数不合法：page_size', '5.1 ★未知 type → 通用兜底（不露 msg）')
  noEngine(detailToUserText([item('way_of_the_future', ['query', 'page_size'], 'Some new constraint failed')]),
    '5.2 ★兜底文案零引擎原文')
  eq(detailToUserText([item('Some_Dot_Case_Type', ['query', 'x'], 'x')]),
    '参数不合法：x', '5.3 未知 type 大小写不敏感地也不认（映射表是精确匹配）')
  eq(detailToUserText([item('', ['query', 'x'], 'x')]),
    '参数不合法：x', '5.4 type 为空串 → 兜底')
  eq(detailToUserText([{ loc: ['query', 'x'], msg: 'x' }]),
    '参数不合法：x', '5.5 type 整个缺失 → 兜底')
  eq(detailToUserText([{ type: 123, loc: ['query', 'x'], msg: 'x' }]),
    '参数不合法：x', '5.6 type 不是字符串（脏数据）→ 兜底')
  eq(detailToUserText([item('novel_thing', [], 'x')]),
    '参数不合法', '5.7 未知 type 且无字段名 → 不带冒号尾巴')
  // msg 即便恰好像人话也不许留：判断"这句是不是自己写的"需要额外证据（type 白名单），
  // 而漏一条引擎原文的代价远大于多弹一句"参数不合法"。所以未知 type 一律兜底。
  eq(detailToUserText([item('future_custom', ['body', 'x'], '关键字重复了')]),
    '参数不合法：x', '5.8 ★未知 type + 中文 msg 也走兜底（不靠猜 msg 是不是人话）')
  eq(detailToUserText([item('future_custom', ['body', 'x'], 'Input should be a valid integer')]),
    '参数不合法：x', '5.9 未知 type + 英文 msg → 兜底')
}

// ---- 6) 脏数据与容器形态（14）----
{
  eq(detailToUserText('项目不存在'), '项目不存在', '6.1 字符串 detail 原样（{"detail": "..."}）')
  eq(detailToUserText('Value error, 项目已存在'), '项目已存在', '6.2 字符串也去框架前缀')
  eq(detailToUserText(''), '', '6.3 空串 → 空（调用方继续走自己的兜底）')
  eq(detailToUserText([]), '', '6.4 空数组 → 空')
  eq(detailToUserText(null), '', '6.5 null → 空')
  eq(detailToUserText(undefined), '', '6.6 undefined → 空')
  eq(detailToUserText({ message: 'x' }), '', '6.7 对象形态（非数组）→ 空（那是 AppError 的形态，走 data.message）')
  // 全是脏数据（译不出任何一条）→ 仍给一句「请求参数不合法」，
  // 而不是让调用方弹「请求失败，请稍后再试」（那会把用户的注意力引向网络/服务）
  eq(detailToUserText(['脏条目', null, 42]), '请求参数不合法', '6.8 数组里全是脏数据 → 请求参数不合法')
  eq(fieldNameOf(['body', 'items', 0, 'name']), 'name', '6.9 loc 里跳过数组下标')
  eq(fieldNameOf(['query', 'page_size']), 'page_size', '6.10 常规两段 loc')
  eq(fieldNameOf(['body']), '', '6.11 只有容器段 → 空')
  eq(fieldNameOf('page_size'), '', '6.12 loc 不是数组 → 空')
  eq(fieldNameOf(undefined), '', '6.13 loc 缺失 → 空')
  eq(fieldNameOf(['body', '', 'code']), 'code', '6.14 空串段跳过')
}

// ---- 7) 传输层错误（无响应）→ 中文人话（14）----
{
  // ★事故原文：`timeout of 30000ms exceeded` 曾整句弹给用户。
  // axios 1.18 的超时错误：code=ECONNABORTED、message 是英文、**无 response**。
  const timeout = { code: 'ECONNABORTED', message: 'timeout of 30000ms exceeded', config: {} }
  const t1 = transportErrorText(timeout)
  eq(t1, '请求超时，服务长时间没有响应，请稍后重试', '7.1 ★ECONNABORTED → 超时人话')
  yes(!/timeout|ms|exceeded/i.test(t1), '7.2 ★超时文案零英文引擎原文（不漏 30000ms）')

  // 开了 clarifyTimeoutError 时 axios 给的是 ETIMEDOUT，同一句人话
  eq(transportErrorText({ code: 'ETIMEDOUT', message: 'timeout of 30000ms exceeded' }),
    t1, '7.3 ETIMEDOUT 与 ECONNABORTED 同义（axios clarifyTimeoutError 开关）')

  const net = transportErrorText({ code: 'ERR_NETWORK', message: 'Network Error' })
  eq(net, '无法连接服务器，请检查后端服务是否已启动', '7.4 ERR_NETWORK → 指向后端未启动')
  yes(!net.includes('Network Error'), '7.5 网络文案零英文引擎原文')

  // ★有 response 的一律不归它管：那是后端说了什么的问题，交给 detailToUserText。
  // 误判成「网络问题」会把用户引到完全错误的方向（去重启后端，而后端好好的）。
  eq(transportErrorText({
    code: 'ECONNABORTED', message: 'timeout of 0ms exceeded',
    response: { status: 500, data: { detail: '后端崩了' } },
  }), '', '7.6 ★有 response → 返回空（不抢后端文案的活）')
  eq(transportErrorText({
    code: 'ERR_NETWORK', message: 'Network Error',
    response: { status: 404, data: {} },
  }), '', '7.7 有 response 时网络错也不误判')

  // 认不出的 code → 空串，让调用方走自己的兜底；**绝不放 error.message**
  eq(transportErrorText({ code: 'ERR_SOMETHING_NEW', message: 'some raw english' }),
    '', '7.8 ★未知 code → 空（不把 message 当文案放出来）')
  eq(transportErrorText({ message: 'timeout of 30000ms exceeded' }),
    '', '7.9 code 缺失 → 空（不靠正则猜 message，跨版本/跨环境会失效）')
  eq(transportErrorText({ code: 'ECONNABORTED', message: 'Request aborted' }),
    t1, '7.10 只看 code 不看 message 文案')

  // 脏数据不得把纯函数炸掉
  eq(transportErrorText(null), '', '7.11 null → 空')
  eq(transportErrorText(undefined), '', '7.12 undefined → 空')
  eq(transportErrorText('ECONNABORTED'), '', '7.13 字符串入参 → 空')
  eq(transportErrorText(42), '', '7.14 数字入参 → 空')
}

/* ---- 8) message_key 链路（8 条）----
 *
 * 后端 AppError 带 `message_key` + `params`（P3 加了 290 条键），前端**必须**消费它：
 * 否则英文界面会把中文 `message` 原样显示 —— 那等于 P3 只做了一半。
 *
 * 这一组就是那条链路的门禁：把 `appErrorText()` 从 `userFacingErrorText` 里摘掉、
 * 或者把次序写成"先 message 后 key"，这里立刻红。
 */
{
  const prev = i18n.global.locale.value
  /* 探针键：8.14 / 8.18 需要「te() 为真但渲染为空串」的键。真目录里没有空文案
     （locales-parity 的 emptyZh/emptyEn 守着），所以运行时注入。必须在本组**之内**、
     用例之前注入 —— 曾经放在组外，用例跑的时候键还不存在，te() 为假，
     两条断言实际走的是回退分支，等于没测到目标逻辑（变异验证时全绿才发现）。 */
  // 键名必须与下面用例里的 message_key **逐字相同**（含 `errors.` 前缀）——
  // 曾经少写了前缀，te() 恒为假，8.14/8.18 实际测的是回退分支（变异验证时
  // 全绿才发现：断言通过不等于断言在测它声称的东西）。
  i18n.global.mergeLocaleMessage('en', { errors: { __probeEmpty: '', __probeEmpty2: '' } })
  i18n.global.mergeLocaleMessage('zh-CN', { errors: { __probeEmpty: '', __probeEmpty2: '' } })
  const as = (locale: string, error: unknown) => {
    i18n.global.locale.value = locale
    return userFacingErrorText(error)
  }
  const KEYED = {
    response: { status: 404, data: { error: 'not_found', message: 'API 12 不存在', message_key: 'errors.api.notFound', params: { p1: '12' } } },
  }
  const NOKEY = { response: { status: 400, data: { error: 'bad_request', message: '我们自己抛的中文 ValueError' } } }
  const BOGUS = { response: { status: 500, data: { error: 'internal', message: '服务器内部错误，请稍后再试', message_key: 'errors.does.notExist' } } }

  eq(as('zh-CN', KEYED), 'API 12 不存在', '8.1 中文界面：按键渲染结果与 message 一致')
  eq(as('en', KEYED), 'API 12 does not exist', '8.2 ★英文界面：按键出英文，不是中文 message')
  eq(as('en', NOKEY), '我们自己抛的中文 ValueError', '8.3 无键 → 回退中文 message（不显示键名）')
  eq(as('en', BOGUS), '服务器内部错误，请稍后再试', '8.4 ★键在当前语言不存在 → 回退 message，不显示键名')
  eq(as('en', { response: { status: 400, data: { message: '纯 message 无键' } } }), '纯 message 无键', '8.5 message_key 缺失字段 → message')
  eq(as('en', { response: { status: 500, data: {} } }), i18n.global.t('errors.request.failed'), '8.6 响应体空 → 通用兜底')
  eq(as('en', { code: 'ECONNABORTED' }), i18n.global.t('errors.network.timeout'), '8.7 无响应 → 传输层文案')
  // 键命中但 params 给错形状：不得炸，也不得把 `{p1}` 原文放出来
  const weird = { response: { status: 404, data: { message: '接口不存在', message_key: 'errors.api.notFound', params: 'not-an-object' } } }
  const out = as('en', weird)
  yes(typeof out === 'string' && out.length > 0 && !out.includes('{p'), '8.8 params 非对象 → 不炸、不放 {p} 原文')

  // ---- 8.9–8.15：审计补强（2026-10-29 对抗审计）----
  // 8.9–8.11：params 形状。数组/Date/嵌套对象都被 `typeof === 'object'` 放过，
  //   于是参数被静默吞掉（渲染出 "API  does not exist" 双空格），嵌套对象更会被
  //   JSON.stringify 进用户可见文案。判据：结果里**既没有双空格也没有 { 与 nested**。
  //   params 形态不合法时的正确行为是**整条回退中文 message**，而不是拿一个
  //   残缺的英文模板硬渲染（`API  does not exist` 这种双空格残句比中文更糟：
  //   它看起来像渲染成功了，用户会以为接口真的叫「API」）。
  //   所以判据是「结果等于 message」，不是「结果不含双空格」。
  const ARRAY_P = { response: { status: 404, data: { message: '接口不存在', message_key: 'errors.api.notFound', params: ['12', 'x'] } } }
  eq(as('en', ARRAY_P), '接口不存在', '8.9 ★数组 params → 整条回退 message（不出双空格残句）')
  const DATE_P = { response: { status: 404, data: { message: '接口不存在', message_key: 'errors.api.notFound', params: new Date(0) } } }
  eq(as('en', DATE_P), '接口不存在', '8.10 ★Date params → 同上')
  const NEST_P = { response: { status: 404, data: { message: '接口不存在', message_key: 'errors.api.notFound', params: { p1: { nested: 1 } } } } }
  eq(as('en', NEST_P), '接口不存在', '8.11 ★嵌套对象 params → 同上（不把结构塞进文案）')

  // 8.12：有键**无 params**。后端 206 处这样的调用点（deps.py 等）。
  //   少了这条，「键命中需 params 存在」这个变异是绿的 —— 一旦有人那么改，
  //   那 206 处会在英文界面集体退回中文而测试全绿。
  const NOPARAM = { response: { status: 403, data: { message: '你不是该项目成员', message_key: 'errors.project.notMember' } } }
  eq(as('en', NOPARAM), 'You are not a member of this project', '8.12 ★有键无 params → 仍按键渲染（覆盖后端 206 处调用点）')
  eq(as('zh-CN', NOPARAM), '你不是该项目成员', '8.13 有键无 params：中文侧同样按键')

  // 8.14：键命中但渲染为空 → 必须回退 message，不能让真实错误被最泛的兜底盖掉。
  //   今天目录里无空串（locales-parity 的 emptyZh/emptyEn 守着），所以这条是
  //   防回归：谁把某条英文文案清空，这里立刻红，而不是线上把错误吞成
  //   「请求失败，请稍后再试」。
  const EMPTYKEY = { response: { status: 400, data: { message: '真实的中文错误：接口 12 不存在', message_key: 'errors.__probeEmpty' } } }
  eq(as('en', EMPTYKEY), '真实的中文错误：接口 12 不存在', '8.14 ★键渲染为空 → 回退 message（不吞真实错误）')

  // 8.15：8.6/8.7 原先拿被测实现的同一个 t() 当期望值（自我确认），换成硬编码字面量。
  eq(as('en', { response: { status: 500, data: {} } }), 'Request failed — try again later.',
    '8.15 空响应体 → 硬编码英文兜底（不用被测表达式当期望值）')
  /* 8.15a ★上面这条测的是 transportErrorText 的硬编码英文兜底。对抗审计
     怀疑它与 errors.request.failed 是「两处独立文案靠人工同步」。
     实测**不是**：把 errors.request.failed 改掉，8.15 与 8.15a **同时**红
     —— 说明兜底值就取自该 key（或与之同源）。
     那这条断言还有什么用？它把「兜底 == 目录文案」这个**隐含耦合**变成显式
     契约：将来谁重构 transportErrorText 把兜底写死成另一句话，8.15 绿着
     （它只比对硬编码字面量）而 8.15a 立刻红。审计原话是"改一处漏一处时
     8.15 仍绿"，而实测改目录那处两条都红 —— 真正会漏的是**只改兜底**那一侧。
     ⚠️ 必须显式把 locale 设成 en 再取 t()：前面 8.19c 等用例会把 locale
     留在 zh-CN，那时取到的是中文模板，断言会因为"两边都等于中文串"而
     假绿（同文件 9.4c 就这么红过一次）。 */
  {
    const prevLocale = i18n.global.locale.value
    i18n.global.locale.value = 'en'
    eq(i18n.global.t('errors.request.failed'), 'Request failed — try again later.',
      '8.15a 兜底文案与 errors.request.failed 一致（两处独立文案不许漂移）')
    i18n.global.locale.value = prevLocale
  }
  eq(as('en', { code: 'ECONNABORTED' }), 'The request timed out — the service did not respond. Try again later.',
    '8.16 无响应 → 硬编码英文超时文案')

  // 8.17：`Object.create({p1:'POLLUTED'})` —— 键在**原型链**上而不在自有键上。
  //   `usableParams` 用 Object.entries 只收自有键，所以这个 p1 不参与渲染；
  //   判据是「渲染结果里不出现 POLLUTED」。少了原型检查，跨 realm 对象/Date
  //   也会走到这里（M4 变异下这条是绿的，说明原先没守住）。
  const PROTO_P = { response: { status: 404, data: { message: '接口不存在', message_key: 'errors.api.notFound', params: Object.create({ p1: 'POLLUTED' }) } } }
  const proto = as('en', PROTO_P)
  yes(!proto.includes('POLLUTED'), `8.17 ★原型链上的 params 不参与渲染（实际 ${JSON.stringify(proto)}）`)

  // 8.18：键命中但**当前语言**那条文案是空串 → 回退 message。
  //   实现里是 `text.trim() ? text : message`；把 trim 判空去掉（M2 变异）时，
  //   这条会红 —— 它守的是「别让真实错误被最泛的兜底盖掉」。
  const EMPTY_CUR = { response: { status: 400, data: { message: '真实的中文错误：令牌已过期', message_key: 'errors.__probeEmpty2' } } }
  eq(as('en', EMPTY_CUR), '真实的中文错误：令牌已过期', '8.18 ★键渲染空串 → 回退 message（trim 判空有效）')

  // 8.19 ★★★ `fallbackLocale: 'zh-CN'` 让 `te()` 恒真（2026-10-29 对抗审计 P0-1）
  //
  //   原实现用 `i18n.global.te(key)` 当闸门，注释写的是"te() 查的是当前语言"。
  //   实测那句注释是错的：`locales/index.ts` 配了 fallbackLocale，于是 te() 的
  //   真实语义是"当前语言**或回退语言**有就算有"。往 zh 目录注入一个 en 没有的
  //   键，locale=en 时 te(key) === true、t(key) 渲染出**中文** —— 英文界面显示
  //   「接口 12 不存在」，中文嵌在英文句子里。
  //
  //   为什么这比"回退中文 message"更糟：message 分支至少是一整句自洽的中文，
  //   而这个形态是"英文句式 + 中文内容"，用户会以为翻译质量差，而不是意识到
  //   这是漏翻译。更关键的是**它今天不会触发**（309 条后端键在 en 目录 0 缺失），
  //   所以闸门看着一直是绿的，直到将来某条 en 漏翻译 —— 而那正是它该拦的时刻。
  //
  //   所以闸门改成下钻当前语言的目录对象（hasKeyInCurrentLocale）。这条断言就是
  //   那条改动的门禁：把闸门换回 te() 它必须红。
  i18n.global.mergeLocaleMessage('zh-CN', { errors: { __probeZhOnly: '接口 {p1} 不存在' } })
  eq('errors.__probeZhOnly' in (i18n.global.getLocaleMessage('en').errors ?? {}), false,
    '8.19a 前置条件：探针键只在 zh 目录有（否则这条测的不是 fallback 洞）')
  eq(i18n.global.te('errors.__probeZhOnly' as never), true,
    '8.19b 前置条件：te() 对该键返回 true（fallbackLocale 所致，正是缺陷所在）')
  // ⚠️ message 与中文模板必须**可区分**。第一版我把 message 也写成「接口 12 不存在」，
  //   于是"回退 message"与"渲染中文模板"产出同一个字符串，断言恒真 —— 变异成 te()
  //   后它照样全绿（实测 EXIT=0，125 条全过）。判据要能分辨两条路径，期望值就得带
  //   一个只有 message 才有的标记。
  const ZH_ONLY = {
    response: {
      status: 404,
      data: {
        message: '后端 message 原文：接口 12 不存在',
        message_key: 'errors.__probeZhOnly',
        params: { p1: '12' },
      },
    },
  }
  eq(as('en', ZH_ONLY), '后端 message 原文：接口 12 不存在',
    '8.19c ★en 漏翻译的键 → 回退中文 message，不得渲染出中文模板')
  // 反向：闸门放行时（zh 界面）渲染的是**模板**，不含 message 那个标记。
  eq(as('zh-CN', ZH_ONLY), '接口 12 不存在', '8.19d 同一键在中文界面照常按键渲染')

  // ---- 8.20–8.23：无键响应体的 message_en（2026-10-30 i18n 第六批）----
  //  413 `payload_too_large` / mock 500 `template_render_failed` / try
  //  `output_too_large` 这类文案带本次数字或配置名，刻意不建目录键，英文由
  //  后端随响应发（`message_en`）。消费者必须二选一，否则英文界面看到中文。
  const EN_BODY = { response: { status: 413, data: { error: 'payload_too_large', message: '请求体超过上限 8MB', message_en: 'The request body exceeds the limit of 8MB' } } }
  eq(as('en', EN_BODY), 'The request body exceeds the limit of 8MB', '8.20 ★无键 + message_en → 英文界面用英文')
  eq(as('zh-CN', EN_BODY), '请求体超过上限 8MB', '8.21 中文界面仍用 message（message_en 不抢中文位）')
  const BLANK_EN = { response: { status: 500, data: { message: '中文原文', message_en: '   ' } } }
  eq(as('en', BLANK_EN), '中文原文', '8.22 message_en 纯空白 = 没提供 → 回落中文')
  // 有键时键优先：键是**当前语言**的唯一真相，message_en 只做无键兜底。
  const BOTH = { response: { status: 404, data: { message: '接口不存在', message_en: 'API missing', message_key: 'errors.api.notFound', params: { p1: '12' } } } }
  eq(as('en', BOTH), 'API 12 does not exist', '8.23 ★有目录键时键优先，message_en 不越位')

  // ---- 8.24–8.26：422 detail 里的 `msg_en`（后端自定义校验器的英文半）----
  //  这些文案是逐条手写的校验原因（"path 必须以 '/' 开头"），目录里没有键，
  //  只能由后端随 422 一起发（见 `errors.py` 的 `_validation_handler`）。
  const VAL_422 = {
    response: {
      status: 422,
      data: {
        detail: [{
          type: 'value_error',
          loc: ['body', 'path'],
          msg: "Value error, path 必须以 '/' 开头",
          msg_en: "path must start with '/'",
        }],
      },
    },
  }
  // value_error 分支**不带字段前缀**（后端文案自己已经点名了 path），
  // 这里断言的就是原样那句，别按其它类型的拼法写。
  eq(as('en', VAL_422), "path must start with '/'",
    '8.24 ★value_error 的 msg_en 在英文界面生效')
  eq(as('zh-CN', VAL_422), "path 必须以 '/' 开头",
    '8.25 中文界面仍用中文 msg（msg_en 不抢位）')
  const VAL_BLANK = {
    response: {
      status: 422,
      data: { detail: [{ type: 'value_error', loc: ['body', 'path'], msg: "Value error, 中文原因", msg_en: '   ' }] },
    },
  }
  eq(as('en', VAL_BLANK), '中文原因',
    '8.26 msg_en 纯空白 = 没提供 → 回落中文 msg')

  // ---- 8.27–8.29：模板要 {p1} 而响应体没给 params（2026-10-30 前端审计 P1）----
  //  后端 `errors.api.notFound` 的 6 个抛出点曾经只给 key 不给 params，
  //  vue-i18n 把 `{p1}` 渲染成空串 → `API  does not exist`（双空格残句）。
  //  修法是双保险：后端补 params（并有守卫钉住），前端遇到缺参数整条回退 message。
  const NO_PARAMS = {
    response: { status: 404, data: { message_key: 'errors.api.notFound', message: '目标接口不存在' } },
  }
  const text = as('en', NO_PARAMS)
  eq(text, '目标接口不存在', '8.27 ★模板要 {p1} 但没给 params → 回退 message（不出双空格残句）')
  eq(text.includes('  '), false, '8.28 回退后的文案里没有连续空格')
  const WITH_PARAMS = {
    response: {
      status: 404,
      data: { message_key: 'errors.api.notFound', message: '目标接口不存在', params: { p1: 12 } },
    },
  }
  eq(as('en', WITH_PARAMS), 'API 12 does not exist', '8.29 params 齐了才用目录模板')
  i18n.global.locale.value = prev
}

/* ---------------------------------------------------------------------------
 * 9. 诊断码（`errors.template.*` / `errors.validate.*`）→ 当前语言
 *
 * `templateErrorText` / `validateIssueText` 有 3 个真实消费点（ExampleEditor.vue
 * 的预览标题、静态校验列表、`m.message.includes(...)` 去重），但**此前零测试**：
 * `diagnostics-key-coverage.test.mts` 只静态查"这个码该不该有键"，不查运行时
 * 渲染出什么。实测印证：把 `diagnosticText` 的闸门换成 `te()`，125 条断言全绿。
 * ------------------------------------------------------------------------ */
{
  const prev = i18n.global.locale.value
  const asT = (locale: string, item: { code?: string | null; message?: string | null }) => {
    i18n.global.locale.value = locale
    return templateErrorText(item)
  }
  // 码表从后端读，是为了让"用哪个码"跟着真源走、不写死键名（码表会变）。
  // 读不到就 skip 这一组，不能假装通过。
  let codeBook: { template?: Record<string, unknown>; validate?: Record<string, unknown> } = {}
  try {
    codeBook = JSON.parse(
      readFileSync(resolve(HERE, '../../backend/scripts/i18n/diagnostics_codes.json'), 'utf8'),
    )
  } catch {
    console.log('· 9.x 跳过：读不到 backend/scripts/i18n/diagnostics_codes.json')
  }
  const tplCodes = Object.keys(codeBook.template ?? {})
  // ★ 哨兵只能用 `stable: true` 的码。非 stable 码是**刻意不建键**的（文案带本次
  //   数字/成员名，按键翻译会丢细节），t() 对它们返回键名本身、走 message 回退 ——
  //   我第一版拿 tplCodes[0]（expression_error，非 stable）当哨兵，9.2 直接红，
  //   差点写成"发现一个缺陷"。实际那是设计口径，不是缺陷。
  const tplStable = tplCodes.filter((c) => (codeBook.template![c] as { stable?: boolean }).stable)
  const valStable = Object.keys(codeBook.validate ?? {}).filter(
    (c) => (codeBook.validate![c] as { stable?: boolean }).stable,
  )
  yes(tplCodes.length > 0 && tplStable.length > 0, '9.1 前置条件：诊断码表非空且有 stable 码')

  // 9.2/9.3 stable 码在两侧都建了键 → 英文界面出英文，中文界面出目录文案
  if (tplStable.length) {
    const TPL = { code: tplStable[0], message: '模板渲染失败（中文原文）' }
    const en = asT('en', TPL)
    const zh = asT('zh-CN', TPL)
    yes(en !== '模板渲染失败（中文原文）' && en !== `errors.template.${tplStable[0]}`,
      `9.2 ★英文界面：stable 码 ${tplStable[0]} 命中 → 出英文（实际 ${JSON.stringify(en)}）`)
    yes(zh !== `errors.template.${tplStable[0]}`,
      `9.3 中文界面：同一码出目录文案，不是键名（实际 ${JSON.stringify(zh)}）`)
  }

  // 9.3b ★ 非 stable 码**必须**走 message 回退，不得把键名显示给用户。
  //   这是"按设计不建键"那一半的门禁：没有它，谁把非 stable 码也建了键（或反向
  //   把 stable 码的键删了），两侧都会把 `errors.template.xxx` 这串键名弹给用户。
  if (tplCodes.length) {
    const nonStable = tplCodes.find((c) => !(codeBook.template![c] as { stable?: boolean }).stable)
    if (nonStable) {
      eq(templateErrorText({ code: nonStable, message: '后端中文原文：表达式第 2 行出错' }),
        '后端中文原文：表达式第 2 行出错',
        `9.3b ★非 stable 码 ${nonStable} → 回退 message，不显示键名`)
    }
  }

  // 9.4 ★ fallbackLocale 洞：只在 zh 有的码，en 界面不得渲染中文模板。
  //   与 8.19 同一个病根（te() 把回退语言也算"有"），但这条链路此前没有断言守着 ——
  //   实测把 diagnosticText 的闸门换成 te()，125 条断言全绿。
  i18n.global.mergeLocaleMessage('zh-CN', {
    errors: { template: { __probeZhOnlyCode: '模板第 {n} 行出错' } },
  })
  const enTpl = i18n.global.getLocaleMessage('en').errors as Record<string, unknown> | undefined
  eq('__probeZhOnlyCode' in ((enTpl?.template as object) ?? {}), false,
    '9.4a 前置条件：探针码只在 zh 目录有')
  eq(i18n.global.te('errors.template.__probeZhOnlyCode' as never), true,
    '9.4b 前置条件：te() 对它返回 true（fallbackLocale 所致）')
  // ⚠️ 必须显式把 locale 切成 en。上一版漏了这句：9.3 的 asT('zh-CN', …) 把 locale
  //   留在中文，于是 9.4c 在中文界面下跑，闸门放行、渲染出中文模板 —— 修复态也红，
  //   差点让我去改一个本来就对的实现。断言失败的**方向**要和缺陷对上。
  i18n.global.locale.value = 'en'
  eq(templateErrorText({ code: '__probeZhOnlyCode', message: '后端中文原文：模板第 3 行出错' }),
    '后端中文原文：模板第 3 行出错',
    '9.4c ★en 漏翻译的码 → 回退中文 message，不得渲染中文模板')

  // 9.5 无 code / code 不在目录 → 回退 message；都没有 → ''
  eq(templateErrorText({ message: '只有 message' }), '只有 message', '9.5 无 code → 回退 message')
  eq(templateErrorText(null), '', '9.6 null → 空串')
  eq(validateIssueText({ code: 'noSuchCode', message: '校验原文' }), '校验原文',
    '9.7 validate 侧未知码 → 回退 message')
  i18n.global.locale.value = prev
}

/* ===========================================================================
 * 10) 后端随错误发来的英文（`message_en`）—— 2026-10-30
 *
 * 带本次细节（变量名/表达式/超时秒数）的文案**不建目录键**（按键翻译会丢细节），
 * 英文由后端一起发。取法规则：目录键优先（code 能唯一确定文案的那批），
 * 否则 en 且英文非空 → 英文，否则 → 中文 message。
 * ========================================================================= */
{
  const prev = i18n.global.locale.value
  i18n.global.locale.value = 'en'
  eq(templateErrorText({ code: 'undefined_variable', message: '变量未定义：fak。', message_en: 'Undefined variable: fak.' }),
    'Undefined variable: fak.', '10.1 ★en + message_en → 用英文（截图里的那条 toast）')
  eq(templateErrorText({ code: 'undefined_variable', message: '变量未定义：fak。', message_en: '' }),
    '变量未定义：fak。', '10.2 en + message_en 是空串 → 回落中文')
  eq(templateErrorText({ code: 'undefined_variable', message: '变量未定义：fak。', message_en: '   ' }),
    '变量未定义：fak。', '10.3 en + message_en 全是空白 → 回落中文')
  eq(templateErrorText({ code: 'undefined_variable', message: '变量未定义：fak。' }),
    '变量未定义：fak。', '10.4 en + 没有 message_en（老后端）→ 回落中文')
  eq(validateIssueText({ code: 'expression_syntax', message: '表达式语法错误：x', message_en: 'Expression syntax error: x' }),
    'Expression syntax error: x', '10.5 ★validate 侧同样取英文')

  i18n.global.locale.value = 'zh-CN'
  eq(templateErrorText({ code: 'undefined_variable', message: '变量未定义：fak。', message_en: 'Undefined variable: fak.' }),
    '变量未定义：fak。', '10.6 ★zh-CN 下 message_en 不许泄漏（中文界面只显示中文）')

  // 目录键优先：code 命中当前语言的键时，用目录里的措辞（那是人工校对过的）
  i18n.global.locale.value = 'en'
  const key = 'errors.template.json_parse_error'
  const hasKey = hasKeyInCurrentLocale(key)
  yes(hasKey, '10.7 前提：json_parse_error 在英文目录里有键（否则 10.8 测不到优先级）')
  if (hasKey) {
    const fromCatalog = i18n.global.t(key as never) as string
    eq(templateErrorText({ code: 'json_parse_error', message: '第 1 行第 2 列：…', message_en: 'Line 1, column 2: …' }),
      fromCatalog, '10.8 ★目录键优先于 message_en（稳定码走人工校对过的措辞）')
  }
  i18n.global.locale.value = prev
}

/* ---------------------------------------------------------------------------
 * 11. 消费点：ExampleEditor 的静态校验列表
 *
 * 这一条是**行为断言的缺口**：9.x 证明了 `validateIssueText` 本身对，但组件里
 * 换成 `{{ w.message }}` 照样能过 —— 同一屏上方 marker 出英文、下方列表出中文。
 * 2026-10-30 审计 P1-2 修的就是这个。判断只靠读源码，所以先剥掉注释：
 * 注释里写一句 `{{ validateIssueText(w) }}` 不能算数（这个假绿踩过两次）。
 * ------------------------------------------------------------------------ */
{
  const codeOnly = (s: string) => s
    .replace(/<!--[\s\S]*?-->/g, '')
    .split('\n')
    .filter((l) => !/^\s*(\/\/|\/\*|\*)/.test(l))
    .join('\n')
  const editor = codeOnly(readFileSync(resolve(HERE, '../src/components/workbench/ExampleEditor.vue'), 'utf8'))
  yes(editor.includes('warn-msg'), '11.1 前提：真的读到了 ExampleEditor 的校验告警列表')
  yes(editor.includes('{{ validateIssueText(w) }}'),
    '11.2 ★告警列表走 validateIssueText（与 marker 同一条判据）')
  // 11.3 原来是「只扫 ExampleEditor、只认精确形态 `{{ x.message }}`」，审计实测
  // 两个方向都错：脚本里的字符串 `'{{ w.message }}'` 被误判，而真实 span
  // `{{ w.message_en || w.message }}` 与 `{{ w.message_en }}` 都放行。
  // 现在扫**全部 .vue 的 <template> 段**（脚本不扫 → 字符串不再误伤），
  // 判据是「表达式里有 .message 且没经过任何函数调用」。
  const tplOf = (src: string) => {
    const m = /<template>([\s\S]*)<\/template>/.exec(src)
    return m ? m[1].replace(/<!--[\s\S]*?-->/g, '') : ''
  }
  const bare: string[] = []
  const walkVue = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const fp = resolve(dir, name)
      if (statSync(fp).isDirectory()) { walkVue(fp); continue }
      if (!name.endsWith('.vue')) continue
      for (const m of tplOf(readFileSync(fp, 'utf8')).matchAll(/\{\{([^}]*)\}\}/g)) {
        const expr = m[1]
        if (/\.message/.test(expr) && !expr.includes('(')) {
          bare.push(`${fp.replace(resolve(HERE, '..') + '/', '')}: {{${expr.trim().slice(0, 40)}}}`)
        }
      }
    }
  }
  walkVue(resolve(HERE, '../src'))
  eq(bare.length, 0, `11.3 ★模板里没有裸 .message 直出（${bare.join('; ')}）`)
  // 自证：注释形态不许满足 11.2；字符串形态不算违规；三种真实变体都要被抓
  const fake = codeOnly('<!-- {{ validateIssueText(w) }} -->\n// {{ validateIssueText(w) }}')
  eq(fake.includes('{{ validateIssueText(w) }}'), false, '11.4 判据自证：注释里的写法不算数')
  const probeTpl = (src: string) => [...(/<template>([\s\S]*)<\/template>/.exec(src)?.[1] ?? '')
    .matchAll(/\{\{([^}]*)\}\}/g)].map((m) => m[1])
    .filter((e) => /\.message/.test(e) && !e.includes('('))
  eq(probeTpl('<template>{{ validateIssueText(w) }}</template>').length, 0,
    '11.5 判据自证：走真源的写法放行')
  eq(probeTpl('<template>{{ w.message_en || w.message }}</template>').length, 1,
    '11.6 ★判据自证：`message_en || message` 变体被抓')
  eq(probeTpl('<template>{{ w.message_en }}</template>').length, 1,
    '11.7 ★判据自证：只读 message_en 也被抓（中文界面会掉英文）')
  eq(probeTpl("<script>const s = '{{ w.message }}'</script>").length, 0,
    '11.8 判据自证：脚本里的字符串不算违规')

  // ---- 11.5–11.8：`userFacingErrorText(e) || t(...)` 的右侧是死代码 ----
  //  2026-10-30 前端审计 P2-6：函数末尾兜了 `errors.request.failed`，三个调用点
  //  以为写了操作专用兜底，实际一次都没生效。要「有具体原因才显示」得用
  //  `specificErrorText`（拿不到就返回空串）。
  const prevLocale = i18n.global.locale.value
  i18n.global.locale.value = 'en'
  eq(specificErrorText(new Error('boom')), '', '11.5 ★specificErrorText 拿不到原因时返回空串')
  eq(userFacingErrorText(new Error('boom')), i18n.global.t('errors.request.failed'),
    '11.6 userFacingErrorText 仍然兜底通用文案（契约没变）')
  i18n.global.locale.value = prevLocale
  const usage = codeOnly(readFileSync(resolve(HERE, '../src/utils/errorText.ts'), 'utf8'))
    + [...codeOnly(readFileSync(resolve(HERE, '../src/components/workbench/ExampleEditor.vue'), 'utf8'))]
  // 直接扫全仓库更实在：任何 `userFacingErrorText(x) ||` 都是死兜底。
  const dead: string[] = []
  const walkSrc = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const fp = resolve(dir, name)
      if (statSync(fp).isDirectory()) { walkSrc(fp); continue }
      if (!/\.(ts|vue)$/.test(name) || name.endsWith('.d.ts')) continue
      const body = codeOnly(readFileSync(fp, 'utf8'))
      body.split('\n').forEach((line, i) => {
        if (/userFacingErrorText\([^)]*\)\s*\|\|/.test(line)) dead.push(`${fp}:${i + 1}`)
      })
    }
  }
  walkSrc(resolve(HERE, '../src'))
  eq(dead.length, 0, `11.7 ★没有 userFacingErrorText(...) || 的死兜底（${dead.join(', ')}）`)
  eq(/userFacingErrorText\([^)]*\)\s*\|\|/.test('const m = userFacingErrorText(e) || t(\'x\')'), true,
    '11.8 判据自证：死兜底形态确实能命中')
}

console.log(fails ? `\n${pass} 条断言：${pass} 通过, ${fails} 失败` : `\n${pass} 条断言全部通过`)
process.exit(fails ? 1 : 0)
