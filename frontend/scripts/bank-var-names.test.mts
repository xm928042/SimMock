// 缓存语义。这一组守的不是「能不能拉到」，而是 D6 列出的三个会真咬人的性质：
//   1) 失败不毒化（对照 ensureFunctions 的既有缺陷）
//   2) 按 projectId 键控（两个项目的变量 id 会撞车）
//   3) 提供显式失效入口（mock 写回会改集合，无推送信号）
// 2026-11-12 追加接口级名册（apiId）的三条性质：
//   4) 同项目不同 apiId 的接口名册不串（各自一条缓存）
//   5) global 名单与 apiId 无关（loadBankVars 仍是只取 global 的薄包装）
//   6) invalidateBankVars(pid) 清掉该项目下 global + 所有 apiId 条目
// 跑法：cd frontend && node --experimental-strip-types scripts/bank-var-names.test.mts
let fails = 0
let checks = 0
function eq(actual: unknown, expected: unknown, label: string) {
  checks++
  const a = JSON.stringify(actual)
  const b = JSON.stringify(expected)
  if (a !== b) {
    fails++
    console.error(`✗ ${label}\n    期望 ${b}\n    实得 ${a}`)
  }
}

// 缓存在模块作用域（进程内），无法用目录隔离；改为同一文件内按顺序跑，
// 每节开头 invalidateBankVars() 清干净。
const {
  loadBankVars,
  getCachedBankVars,
  invalidateBankVars,
} = await import('../src/utils/bankVarNames.ts')

// ---- 1) 失败不毒化：第一次失败后，重试要能成功 ----
{
  invalidateBankVars()
  const calls: number[] = []
  // 用依赖注入替掉网络层：第一次抛，第二次给数据
  const { setBankVarFetcher } = await import('../src/utils/bankVarNames.ts')
  setBankVarFetcher(async (pid: number) => {
    calls.push(pid)
    if (calls.length === 1) throw new Error('network down')
    return {
      global: [{ name: 'auth_token', description: '登录态', source: '手动' }],
      interface: [],
    }
  })

  const first = await loadBankVars(7)
  eq(first, [], '第一次失败 → 返回空数组（调用方不崩）')
  eq(getCachedBankVars(7), null, '失败不写缓存（这是与 ensureFunctions 毒化缺陷的分界）')

  const second = await loadBankVars(7)
  eq(second.map((v) => v.name), ['auth_token'], '重试能成功（毒化缺陷下这里会永远是 []）')
  eq(calls.length, 2, '确实重发了请求')
  setBankVarFetcher(null)
}

// ---- 2) projectId 键控：切项目必须换数据 ----
{
  invalidateBankVars()
  const { setBankVarFetcher } = await import('../src/utils/bankVarNames.ts')
  const seen: number[] = []
  setBankVarFetcher(async (pid: number) => {
    seen.push(pid)
    return {
      global: [{ name: `var_of_${pid}`, description: null, source: '手动' }],
      interface: [],
    }
  })

  const a = await loadBankVars(1)
  eq(a.map((v) => v.name), ['var_of_1'], '项目 1 的数据')

  // 不 force：同项目走缓存，不再发请求
  const a2 = await loadBankVars(1)
  eq(seen.length, 1, '同项目第二次不发请求')

  const b = await loadBankVars(2)
  eq(b.map((v) => v.name), ['var_of_2'], '项目 2 拿到自己的数据（不是 A 的残留）')
  eq(getCachedBankVars(1), null, '切到 B 后 A 的缓存视同失效（id 撞车的防护）')
  eq(getCachedBankVars(2).map((v) => v.name), ['var_of_2'], 'B 的缓存可用')
  setBankVarFetcher(null)
}

// ---- 3) 显式失效 + force ----
{
  invalidateBankVars()
  const { setBankVarFetcher } = await import('../src/utils/bankVarNames.ts')
  let n = 0
  setBankVarFetcher(async () => {
    n++
    return { global: [{ name: `v${n}`, description: null, source: '手动' }], interface: [] }
  })

  await loadBankVars(3)
  await loadBankVars(3, { force: true })
  eq(n, 2, 'force=true 绕过缓存重拉')

  invalidateBankVars(3)
  eq(getCachedBankVars(3), null, 'invalidateBankVars(pid) 清掉该项目缓存')

  await loadBankVars(3)
  eq(n, 3, '失效后重新拉取')
  setBankVarFetcher(null)
}

// ---- 4) projectId 为 0 / 空：不发请求 ----
{
  invalidateBankVars()
  const { setBankVarFetcher } = await import('../src/utils/bankVarNames.ts')
  let called = false
  setBankVarFetcher(async () => {
    called = true
    return { global: [], interface: [] }
  })
  eq(await loadBankVars(0), [], 'projectId=0（未选中项目）→ 空数组')
  eq(called, false, '且不发请求')
  setBankVarFetcher(null)
}

// ---- 5) 同项目不同 apiId：接口名册不串 ----
{
  invalidateBankVars()
  const { setBankVarFetcher, loadBankVarNames, getCachedBankVarNames } =
    await import('../src/utils/bankVarNames.ts')
  const seen: Array<{ pid: number; apiId: number | null }> = []
  setBankVarFetcher(async (pid: number, apiId?: number | null) => {
    seen.push({ pid, apiId: apiId ?? null })
    return {
      global: [{ name: `g_of_${pid}`, description: null, source: '手动' }],
      interface: apiId == null
        ? []
        : [{ name: `i_of_${apiId}`, description: null, source: '自动写入' }],
    }
  })

  const a = await loadBankVarNames(1, 11)
  const b = await loadBankVarNames(1, 22)
  eq(a.interface.map((v) => v.name), ['i_of_11'], 'apiId=11 的接口名册')
  eq(b.interface.map((v) => v.name), ['i_of_22'], 'apiId=22 的接口名册（不串）')
  eq(getCachedBankVarNames(1, 11)?.interface.map((v) => v.name), ['i_of_11'],
    'apiId=11 的缓存独立')
  eq(getCachedBankVarNames(1, 22)?.interface.map((v) => v.name), ['i_of_22'],
    'apiId=22 的缓存独立')

  // 同 (project, apiId) 第二次命中自己的缓存，不重发
  await loadBankVarNames(1, 11)
  eq(seen.length, 2, '同项目不同 apiId 各自缓存、互不覆盖')
  // global 是项目级的：两次拉取里完全一致
  eq(a.global.map((v) => v.name), b.global.map((v) => v.name),
    'global 名单与 apiId 无关')
  setBankVarFetcher(null)
}

// ---- 6) loadBankVars 仍是「只取 global」的薄包装 ----
{
  invalidateBankVars()
  const { setBankVarFetcher, loadBankVarNames, loadBankVars, getCachedBankVars } =
    await import('../src/utils/bankVarNames.ts')
  let calls = 0
  setBankVarFetcher(async (pid: number) => {
    calls++
    return {
      global: [{ name: `g${pid}`, description: null, source: '手动' }],
      interface: [{ name: `i${pid}`, description: null, source: '自动写入' }],
    }
  })

  const withApi = await loadBankVarNames(5, 99)
  eq(withApi.global.map((v) => v.name), ['g5'], '带 apiId 时 global 仍是项目级名单')
  eq(withApi.interface.map((v) => v.name), ['i5'], '带 apiId 时 interface 是接口级名单')

  const legacy = await loadBankVars(5)
  eq(legacy.map((v) => v.name), ['g5'], 'loadBankVars 只返回 global（不掺 interface）')
  eq(getCachedBankVars(5).map((v) => v.name), ['g5'], 'getCachedBankVars 只返回 global')
  eq(calls, 2, 'apiId 条目与 global 条目是两次独立拉取')
  setBankVarFetcher(null)
}

// ---- 7) invalidateBankVars(pid) 清掉该项目下 global + 所有 apiId 条目 ----
{
  invalidateBankVars()
  const { setBankVarFetcher, loadBankVarNames, getCachedBankVarNames } =
    await import('../src/utils/bankVarNames.ts')
  setBankVarFetcher(async (pid: number, apiId?: number | null) => ({
    global: [{ name: `g${pid}`, description: null, source: '手动' }],
    interface: apiId == null
      ? []
      : [{ name: `i${pid}_${apiId}`, description: null, source: '自动写入' }],
  }))

  await loadBankVarNames(3, 44)
  await loadBankVarNames(3, 45)
  eq(getCachedBankVarNames(3, 44)?.interface.map((v) => v.name), ['i3_44'],
    '接口 44 已缓存')
  eq(getCachedBankVarNames(3, 45)?.interface.map((v) => v.name), ['i3_45'],
    '接口 45 已缓存')

  invalidateBankVars(3)
  eq(getCachedBankVarNames(3, 44), null, 'invalidateBankVars(pid) 清掉接口缓存')
  eq(getCachedBankVarNames(3, 45), null, '并清掉该项目下全部 apiId 条目')
  eq(getCachedBankVarNames(3), null, 'global 条目同项目一并清掉')
  eq(getCachedBankVars(3), null, '既有 getter 同步失效')
  setBankVarFetcher(null)
}

if (fails) {
  console.error(`\nbank-var-names：${checks} 条断言，${fails} 条失败`)
  process.exit(1)
}
console.log(`\n全部通过（bank-var-names：${checks} 条断言）`)
