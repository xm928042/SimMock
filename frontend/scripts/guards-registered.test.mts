/**
 * 守卫注册守卫：scripts/ 下每个 .test.mts 都必须出现在 package.json 的 test 脚本里。
 *
 * 2026-10-28 发现 scripts/asset-id-filter.test.mts 写了 41 条断言、单独跑全过，
 * 却从没进 npm test —— 守卫写好了却不在门禁上跑，等于没写。
 * 这是唯一一个漏网的，但没有任何机制防止第二次发生，于是有了本文件。
 */
import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const pkg = JSON.parse(readFileSync(`${root}package.json`, 'utf8'))
/* 判据原来扫**所有** script（`Object.values(pkg.scripts).join(' && ')`）。
   2026-10-30 第六轮审计推翻了它，见下方 SCRIPT_WHITELIST。 */
const files = readdirSync(`${root}scripts`).filter((f) => f.endsWith('.test.mts')).sort()

/* ★ P0-1：`test` 键消失时，本守卫为一个**空链**背书（2026-10-30 第六轮审计）。
 *
 * `(pkg.scripts?.test ?? '').split(' && ')` 在 test 键缺失时得到 `['']`：
 * 长度 1、unloadable 为空、redSegments 为空 —— 于是输出
 *   ✓ 1 段链都能加载（0 段解析失败）
 *   ✓ 0 段红
 * 实测：把 test 键改名成 test:main 后 rc=0，3/3 全绿。
 * 而此时 `npm test` 实际报 "Missing script: test"，**整个门禁不存在**。
 *
 * 这条不是"更小心"，而是这个失效有一个特征：segments 里没有任何一段
 * 能对应到 scripts/ 下的真实文件。所以断言"test 键存在且非空 + 段数够多"。
 * 段数下限取 60（当前 74，留出增长空间；写成 ===74 会让加守卫就红，
 * 那是把"新增守卫"变成"必须同时改这里"，不必要地耦合）。 */
yes(typeof pkg.scripts?.test === 'string' && pkg.scripts.test.trim().length > 0,
  'package.json 有非空的 test script（没有它，下面整组都是为一条空链背书）',
  'pkg.scripts.test 缺失或为空 —— npm test 会直接报 Missing script，门禁不存在')
const segments = (pkg.scripts?.test ?? '').split(' && ')
yes(segments.length >= 60,
  `test 链有 ${segments.length} 段（≥60）`,
  `只解析到 ${segments.length} 段。若 test 键被改名/拆走，本守卫会为一个空链背书`
  + '（实测改名后输出「✓ 1 段链都能加载」而 npm test 实际报 Missing script）')

console.log(`\n== ${files.length} 个守卫文件是否都注册进 npm test 链 ==`)

/* ★ P1-4：孤儿守卫 —— 注册进**非 test** script 即全绿（2026-10-30 第六轮审计）。
 *
 * 原判据用 `allScripts`（所有 script 拼接）判断"已注册"。这放宽了"注册"的
 * 定义：一个守卫只要出现在**任何** npm script 里就算数，而下面真正跑它的
 * 只有 `pkg.scripts.test`。两者的"注册"定义不同，于是出现一条通道：
 *
 *   实测：新建 scripts/zzz-orphan-probe.test.mts，只在 test:extra 注册，
 *   npm test 完全不引用它 → rc=0，输出「✓ 75 个守卫全部已注册」。
 *
 * 这正是本守卫 2026-10-28 立旨要防的 asset-id-filter 事故，只是换了个键名。
 * 原注释给的理由（避免把 canonical-gate / dom-roundtrip 误报成漏网）成立，
 * 但代价是放开这个通道 —— 所以改成**显式白名单**而不是所有 script 的并集：
 * 那两个守卫是刻意分开跑的，写下来；将来再加键名要显式加进白名单，
 * 而不是靠"所有 script"这个宽定义顺手放过。 */
const SCRIPT_WHITELIST = ['test', 'test:canonical-gate', 'test:dom-roundtrip']
const gatedScripts = SCRIPT_WHITELIST
  .map((k) => pkg.scripts?.[k] ?? '')
  .filter((s) => s.length > 0)
  .join(' && ')
const missing = files.filter((f) => !gatedScripts.includes(`scripts/${f}`))
yes(missing.length === 0, missing.length === 0
  ? `${files.length} 个守卫全部已注册进 ${SCRIPT_WHITELIST.filter((k) => pkg.scripts?.[k]).join(' / ')}`
  : `有 ${missing.length} 个守卫没注册进 npm test 链：${missing.join(', ')}`,
  '只注册进其它 script（如 test:extra）不算 —— npm test 不会跑它，'
  + '这正是 2026-10-28 asset-id-filter 事故的形态。'
  + '若确有理由单独跑，请显式加进上面 SCRIPT_WHITELIST 并说明原因')

/* 反向：注册表里引用了不存在的文件（原判据用 allScripts，与上面同源地放宽了）。
   这里同样只认白名单内的 script —— 一个只被 test:extra 引用的幽灵文件，
   npm test 碰不到它，报出来只会把人引去修一个不在门禁上的东西。 */
const referenced = [...gatedScripts.matchAll(/scripts\/([a-z0-9.-]+\.test\.mts)/g)].map((m) => m[1])
const ghost = referenced.filter((f) => !files.includes(f))
yes(ghost.length === 0, ghost.length === 0
  ? `注册表 ${referenced.length} 项全部有对应文件`
  : `注册表指向不存在的文件：${ghost.join(', ')}`)

/* ★ 注册 ≠ 能跑（2026-10-29 对抗审计，上面那条只查字符串，抓不到这类）。
 *
 * 实测漏洞：tpl-completion / tpl-completion-provider 两段**明明在 test 链
 * 字符串里**，却漏了 `--import ./scripts/register-guard-hook.mjs`，而它们
 * import 的 src/utils/tplCompletion.ts 用了 `@/locales` 别名 —— 没有那个
 * loader 就 ERR_MODULE_NOT_FOUND。这两个守卫在 CI 里从来没通过过，
 * 而"已注册"这条断言对它们全绿。
 *
 * 所以这里把链上每一段**真的跑一遍**，只认一种失败是注册缺陷：
 * 模块解析失败（ERR_MODULE_NOT_FOUND / Cannot find package|module）。
 * 断言红不算 —— 那是该守卫自己的事（并行会话改一半的守卫就会红，
 * 不能因此连坐"注册表有问题"）。
 *
 * 耗时：实测 71 段逐个 spawn 共约 12 秒，最慢一段 923ms，全部有界。
 * ⚠️ 第一版我把结果接进 `| tail -8`，管道缓冲让输出迟迟不落地，
 *   被当成超时挂起 —— 不是死循环，是管道。现在直接收进变量。
 */
import { spawnSync } from 'node:child_process'
const unloadable: string[] = []
/* ★ 排除自己，否则指数级自 spawn（2026-10-29 第三轮审计 P2-2 连带发现）。
 *
 * 本守卫在链上，而它 spawn 链上每一段 —— 于是它 spawn 自己、自己里
 * 再 spawn 自己…… 每一层都受 30s timeout 兜住，所以以前"能跑完"，
 * 但代价是层数 × 段数。实测 HEAD 版 65 秒（我 commit message 里写
 * "约 12 秒"，那个数字我没测准，实际差 5 倍），且并行会话的红守卫
 * 越多、层内越慢，逼近 timeout 时会出现"某层没跑完就被杀"的不稳定。
 *
 * 排除自己不影响覆盖：本文件是否注册，由上面第一条断言（扫 package.json
 * 字符串）与 npm 实际调用保证；它不需要通过"spawn 自己"来证明。 */
const SELF = 'guards-registered.test.mts'
const redSegments: string[] = []
for (const seg of segments) {
  const m = /scripts\/([a-z0-9.-]+\.test\.mts)/.exec(seg)
  if (!m) continue
  if (m[1] === SELF) continue
  const r = spawnSync(seg, { shell: true, cwd: root, encoding: 'utf8', timeout: 30_000 })
  const out = `${r.stdout ?? ''}${r.stderr ?? ''}`
  if (r.status !== 0 && /ERR_MODULE_NOT_FOUND|Cannot find (?:package|module)/.test(out)) {
    unloadable.push(`${m[1]}：模块解析失败（多半漏 --import ./scripts/register-guard-hook.mjs）`)
  } else if (r.status !== 0) {
    /* 双保险：正常路径下 SELF 已被上面的 continue 跳过，这里再挡一次。
     * 第五轮审计实测：把上面那行 continue 删掉，redSegments 里会残留
     * `guards-registered.test.mts（? 条断言红）` —— 那是它 spawn 的
     * 子进程（自己）的输出被当成了第 N 段的输出。`?` 是 fallback，
     * 读者会以为本守卫自己红了。注释整段论证"如实报告不误伤"，
     * 却漏了这一条路径。 */
    if (m[1] === SELF) continue
    redSegments.push(`${m[1]}（${(out.match(/(\d+) 条断言[，：](\d+) 通过 \/ (\d+) 失败/) || [])[3] ?? '?'} 条断言红）`)
  }
}
yes(unloadable.length === 0, unloadable.length === 0
  ? `${segments.length} 段链都能加载（0 段解析失败）`
  : `链上有 ${unloadable.length} 段注册了却加载不了：\n    ${unloadable.join('\n    ')}`)

/* ★ 把「断言红」的段也如实报出来（2026-10-29 第三轮审计 P2-2）。
 *
 * 上面那条只说"能加载"，读起来像"链是绿的"。实测 `npm test` 是
 * `&&` 链：第 17 段 asset-library-edit 有 55 条红，npm 立刻退出，
 * 第 18–72 段**一次都没跑**。我在 commit message 里写"glossary-bans
 * 6/6 通过（EXIT=0）"—— 单独跑确实如此，但读者会以为 `npm test` 绿。
 *
 * 这里不修那些红（是并行会话改一半的守卫，不归我），但把
 * **"注册 ≠ 能跑绿"** 变成这条守卫自己输出的事实：它逐个跑完 72 段，
 * 于是这份红名单比 `npm test` 给出的更完整（npm 只让你看到第一段红）。
 * 上面那条照旧只判"加载失败"—— 断言红不算注册缺陷，不能连坐。 */
console.log(`\n== 链上断言为红的段（不由本守卫判红，仅如实报告）==`)
console.log(redSegments.length === 0
  ? '✓ 0 段红'
  : `✗ ${redSegments.length} 段断言红：\n    ${redSegments.join('\n    ')}`
    + `\n    → npm test 是 && 链，遇到第一段红就退出，其后各段不会被执行。`
    + `\n    → 所以「某守卫单独跑绿」不等于「npm test 覆盖到它」，两者要分开说。`)

/* ★ 运行时主验收的「存在性」由 CI 兜住（2026-11-03 第五轮审计 P0-2）。
 *
 * audit-adaptive.runtime.mjs 要起前后端双服务，不能进 npm test；但它的
 * 主验收地位写进了 AGENTS.md 的 Definition of Done。如果脚本被删/改名、
 * 或 npm script 指针断掉，文档还会宣称有主验收 —— 所以至少在这里把
 * 「声明 + 文件」钉住。真正执行仍由 DoD 的 `npm run test:audit-adaptive`
 * 保证，本断言不假装跑过它。 */
const runtimeScript = pkg.scripts?.['test:audit-adaptive'] ?? ''
yes(
  runtimeScript.includes('scripts/audit-adaptive.runtime.mjs')
    && existsSync(`${root}scripts/audit-adaptive.runtime.mjs`),
  'test:audit-adaptive 指向存在的主验收脚本',
  '缺 test:audit-adaptive 或文件不存在 —— 查询栏改动的主验收会静默消失',
)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
