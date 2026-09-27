/**
 * mayHaveBindPlaceholder 的断言（"要不要问用户"的 UX 提示）
 *
 * 跑法（抄在 bankWriteGuard.ts 头部注释里，此处可查）：
 *   cd frontend && node --experimental-strip-types \
 *     --import 'data:text/javascript,import{register}from"node:module";register("./scripts/bank-write-guard-alias-hook.mjs")' \
 *     scripts/bank-write-guard.placeholder.test.mts
 *   预期末行「N passed, 0 failed」，退出码 0。
 *
 * 关键认知：这不是正确性依据。后端 sql_bind_placeholders 才是唯一判定
 * "缺哪个占位"的地方。这里唯一必须成立的不变量是【超集】：
 *   后端会认的占位，前端一定要问。
 * 漏问（前端说 skip、后端 400）= 用户被堵死且界面里无处填参数；
 * 误问（前端问了、后端不认）只是多一个可留空的输入框。
 *
 * 下面第二、三组的期望值是**问后端求证过的**（本文件第一版就写反过 3 条，
 * 其中 `:request.path` 被我误判为"后端不认"，若照错误断言改代码就会漏问它
 * ——它其实是完全合法的占位，bind_sql_params 能正常绑）。改断言前先问后端。
 */
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const FE_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..')
// 被测文件路径：默认仓库内那份；变异验证时可指向仓库外的副本（FE_SRC 仍指向
// 别名根，否则 @/api/bank 解析不到）。两个变量分开是为了让"改坏源码→看它变红"
// 不必把副本塞进 src/。
const GUARD = pathToFileURL(process.env.BANK_WRITE_GUARD_SRC
  || join(process.env.FE_SRC || join(FE_ROOT, 'src'), 'utils', 'bankWriteGuard.ts')).href
const { mayHaveBindPlaceholder } = await import(GUARD) as {
  mayHaveBindPlaceholder: (sql: string) => boolean
}

let pass = 0
let fail = 0
function is(sql: string, want: boolean, why: string) {
  const got = mayHaveBindPlaceholder(sql)
  if (got === want) {
    pass++
    console.log(`PASS  ${want ? 'ask ' : 'skip '} ${JSON.stringify(sql)}  — ${why}`)
  } else {
    fail++
    console.log(`FAIL  want=${want} got=${got} ${JSON.stringify(sql)}  — ${why}`)
  }
}

// ---------------------------------------------------------------------------
// 一、超集不变量：后端 sql_bind_placeholders 实测会命中的，一律必须问。
// 与后端 _BIND_RE = ":request\." + 段(.段)*（段首 [A-Za-z_]）逐条对应。
// 改任一侧都会在这里变红。
// ---------------------------------------------------------------------------
const BACKEND_HITS = [
  ':request.query.name',            // 参数化写，最常见
  ':request.query.id',
  ':request.headers.x-token',       // 点分段允许 - 和 @
  ':request.headers.authorization',
  ':request.body.user.id',          // body 段可多级嵌套
  ':request.body',                  // 整个 body 当值
  ':request.path',                  // 无点号段的特例：后端照样认
  ':request.method',
  ':response.body.name',
  ':response.status',
  'UPDATE t SET name=:request.query.a WHERE b=:request.query.b',  // 一句多占位
  '  \n SELECT 1 WHERE x = :request.query.id  \n ',                // 空白不影响
  'SELECT 1 WHERE x=:request.headers.X-Token',                     // 大写段名
  'SELECT 1 WHERE x=:request.a.b.c.d',                             // 多级点段
]
for (const sql of BACKEND_HITS) {
  is(sql, true, '后端 sql_bind_placeholders 会命中 → 漏问就是死路')
}

// ---------------------------------------------------------------------------
// 二、后端实测不命中：不必问（少问在这里是优点，前提是不会触发 400）
// ---------------------------------------------------------------------------
const BACKEND_MISSES = [
  "UPDATE t SET name='z' WHERE id=1",                 // 非参数化写：最常见形态，零打扰
  'DELETE FROM t',                                   // 无 WHERE 删：仍走红框，只是不问 ctx
  'SELECT id, name FROM t ORDER BY id LIMIT 100',    // 普通读
  "SELECT 'a:b' AS s",                               // 串里的冒号
  'SELECT 1 WHERE t = 12:30.00',                     // 冒号+点但段首是数字
  'SELECT 1 /* note: x.y */ WHERE id=1',             // 注释里 ": x.y"（冒号后有空格）
  ':request',                                        // 缺点号段，后端正则要求 ":request."
  '',                                                // 空串不得抛异常
]
for (const sql of BACKEND_MISSES) {
  is(sql, false, '后端不命中 → 不必打扰用户')
}

// ---------------------------------------------------------------------------
// 三、刻意偏宽：后端不认但仍先问，宁可多问一次
// （手册里说的"偏宽"就是这一组，别把第一、二组当偏宽的例子）
// ---------------------------------------------------------------------------
is('SELECT id FROM t WHERE a = :Vars.x', true, '未知前缀：后端会 400 点名，前端不替它猜')
is('SELECT id FROM t WHERE a = :Request.query.x', true, '大小写不同的前缀：先问，后端说它不认')
// 拼错的名字（:resp.onse.x）：后端会 400 点名"不支持的绑定占位"，先问一次
// 让用户有机会改对；只多一个可留空的输入框，代价可忽略
is('SELECT id FROM t WHERE a = :resp.onse.x', true, '拼错的段名：先问，用户有机会改对')
// 段名是中文：后端正则是 ASCII-only，永远不命中，**问也没用**
//（真填了仍是非法 SQL → 驱动语法错，与本任务无关的既存行为），故不问
is('SELECT id FROM t WHERE a = :变量.x', false, '非 ASCII 段名：后端也不认，问了也修不好')

// ---------------------------------------------------------------------------
// 四、鲁棒性：非法输入不抛，一律判 false
// ---------------------------------------------------------------------------
for (const w of [null, undefined, 0, {}] as any[]) {
  let threw = false
  let got: any
  try { got = mayHaveBindPlaceholder(w) } catch { threw = true }
  if (!threw && got === false) {
    pass++
    console.log(`PASS  skip  ${JSON.stringify(w)}  — 非法输入不抛，返回 false`)
  } else {
    fail++
    console.log(`FAIL  ${JSON.stringify(w)} threw=${threw} got=${got}`)
  }
}

// ---------------------------------------------------------------------------
// 五、幂等 / 无状态：同一输入连调两次必须同结果。
// 带 /g 的模块级共享正则会因 lastIndex 粘连而第二次返回 false——
// 那正是"测试单跑绿、真机连点两次就错"的典型坑，必须钉死。
// ---------------------------------------------------------------------------
{
  const sql = ':request.query.name'
  const first = mayHaveBindPlaceholder(sql)
  const second = mayHaveBindPlaceholder(sql)
  if (first === true && second === true) {
    pass++
    console.log('PASS  ask  连调两次仍为 true  — 无 lastIndex 粘连（/g 共享正则会在这里变红）')
  } else {
    fail++
    console.log(`FAIL  幂等性破坏：first=${first} second=${second}`)
  }
}

console.log(`\n${pass} passed, ${fail} failed`)
if (fail > 0) process.exit(1)
