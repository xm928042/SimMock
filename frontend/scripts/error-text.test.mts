/**
 * 后端 422 与传输层错误 → 中文人话映射的断言（utils/errorText.ts）。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/error-text.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================= 断言清单（8 组 / 118 条）============================
 *   1) 区间类 type（12，★含 422 事故 less_than_equal 与 ge 越界）
 *   2) 缺失 / 类型 / 长度（24）
 *   3) 取值域与多余参数（9，★含多条拼接与超 3 条截断）
 *   4) 我们自己抛的 value_error（17，★不许把英文当成自己人话）
 *   5) 未知 type 走兜底（9，★★本文件的核心：不得出现任何英文引擎原文）
 *   6) 脏数据与容器形态（18）
 *   7) 传输层错误（14，★★超时事故：`timeout of 30000ms exceeded` 曾整句弹出）
 *   8) message_key 链路（15，★★P3 收口：英文界面必须出英文，不是中文 message）
      —— 含 params 形状（数组/Date/嵌套对象）、有键无 params、渲染为空回退
 *
 * 各组条数与下面的 `// ---- N) …（条数）----` 一律对得上，改断言时同步改这两处。
 * 编号在组内连续递增。
 * ===========================================================================
 */
import { detailToUserText, fieldNameOf, transportErrorText, userFacingErrorText } from '../src/utils/errorText.ts'
import { i18n } from '../src/locales/index.ts'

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

// ---- 2) 缺失 / 类型 / 长度（24）----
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

// ---- 4) 我们自己抛的 value_error（14）----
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

// ---- 6) 脏数据与容器形态（8）----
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

// ---- 7) 传输层错误（无响应）→ 中文人话（13）----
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
  eq(as('en', { response: { status: 500, data: {} } }), 'Request failed — please try again later.',
    '8.15 空响应体 → 硬编码英文兜底（不用被测表达式当期望值）')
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
  i18n.global.locale.value = prev
}


console.log(fails ? `\n${pass} 条断言：${pass} 通过, ${fails} 失败` : `\n${pass} 条断言全部通过`)
process.exit(fails ? 1 : 0)
