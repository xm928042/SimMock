/**
 * 「资源 ID」筛选框的取值校验 + 类型筛选值映射（2026-10-09）
 *
 * 被测：`src/utils/assetLibrary.ts` 的 `parseAssetIdFilter` / `assetKindParam`
 * 跑法：cd frontend && node --experimental-strip-types scripts/asset-id-filter.test.mts
 *   整组跑：cd frontend && npm test
 * 预期末行「N 条断言全部通过」，退出码 0。
 *
 * ## 为什么这两个函数值得一份独立用例（而不是塞进 asset-library.test.mts）
 *
 * 那一份的组 11 有几组是**读源码文本**做断言的（查 `.al-ref` 有没有 monospace），
 * 适合钉「结构没被改坏」。但 ID 校验的价值全在**边界值的行为**上：
 * 空串是 0 还是 null、`1e3` 收不收、`0` 放不放行 —— 这些必须**真的调函数**才验得了，
 * 读源码永远只能证明「代码长这样」，不能证明「跑起来是这个结果」。
 *
 * ⚠️ 每个断言都必须能在一处**故意写错**时变红，否则就是恒真。
 *   所以下面全部是对**具体输入 → 具体输出**的判定，没有一条是「函数存在」。
 */
import {
  assetIdInvalidMessage,
  ASSET_KIND_OPTIONS,
  assetKindParam,
  parseAssetIdFilter,
} from '../src/utils/assetLibrary.ts'

let pass = 0
let fails = 0

/** 判定「实际 == 期望」，失败时打印双方（不打印的话只能靠肉眼数红条） */
function yes(got: unknown, expected: unknown, label: string): void {
  const ok = JSON.stringify(got) === JSON.stringify(expected)
  if (ok) pass += 1
  else {
    fails += 1
    console.log(`✗ ${label}`)
    console.log(`    期望 ${JSON.stringify(expected)}，实际 ${JSON.stringify(got)}`)
  }
}

/* ===========================================================================
 * 1. parseAssetIdFilter —— 空输入
 * ===========================================================================
 * 这组是**本次功能的头号陷阱**：`Number('')` 是 0 而不是 NaN。
 * 若按 `Number()` 那一套写，用户清空搜索框就会变成「查 id=0」，
 * 后端 ge=1 拦下 → 弹一个与「我刚清空了搜索框」毫无关系的 422。
 */
console.log('\n== 1) 空输入 = 不过滤（不是 0、不是 NaN、不是报错） ==')
{
  // ⚠️ 三种「用户什么都没输」的写法必须等价：v-model 清空、初始值、null
  for (const raw of ['', '   ', '\t', null, undefined]) {
    yes(parseAssetIdFilter(raw), { ok: true, value: null }, `「${String(raw)}」→ 不过滤`)
  }
}

/* ===========================================================================
 * 2. parseAssetIdFilter —— 合法正整数
 * ========================================================================= */
console.log('\n== 2) 合法正整数原样通过 ==')
{
  for (const [raw, want] of [['1', 1], ['12', 12], ['6', 6], ['999999', 999999]] as const) {
    yes(parseAssetIdFilter(raw), { ok: true, value: want }, `${raw} → ${want}`)
  }
  // 前后空格要容忍：用户从 `asset:12` 里复制时常常带上分隔符
  yes(parseAssetIdFilter('  12  '), { ok: true, value: 12 }, '两端空格被容忍')
  // 前导零：口径是「用户敲什么我们就认什么」，转成数字后仍是 12
  // （不是 bug：`012` 与 `12` 指向同一个资源）
  yes(parseAssetIdFilter('012'), { ok: true, value: 12 }, '前导零归一为同一个数字')
}

/* ===========================================================================
 * 3. parseAssetIdFilter —— 非法值（每条都对应一种「看起来像数字」的坑）
 * ========================================================================= */
console.log('\n== 3) 非法值一律拒绝，且话术唯一 ==')
{
  const bad = [
    'abc',        // 纯字母
    '12abc',      // ⚠️ Number() 会给 NaN，但如果哪天改成 parseInt 就成了 12
    '1.5',        // 小数：id 不存在这种形态
    '-1',         // 负数：后端 ge=1 会拦，但报错对用户无指导性
    '+12',        // ⚠️ Number('+12') 是 12 —— 收下它就等于「多一种用户没想过的写法」
    '1e3',        // ⚠️ Number('1e3') 是 1000 —— 科学计数法会被静默当成另一个 id
    '0x1f',       // ⚠️ Number('0x1f') 是 31 —— 十六进制
    'asset:12',   // ⚠️ 用户把整串引用粘进来了（这是最可能发生的那个）
    '１２',       // 全角数字：Number() 会认，但后端 / URL 语境下并非如此
    '1,000',      // 千分位
    ' ',          // 空白已在组 1 覆盖，此处确保不会混进「非法」
  ] as const
  for (const raw of bad) {
    if (raw.trim() === '') continue   // 组 1 的职责，别在这里重复计数
    yes(parseAssetIdFilter(raw), { ok: false, message: assetIdInvalidMessage() },
       `「${raw}」被拒`)
  }
  // 0 单独列：它能通过 /^\d+$/ 但后端 ge=1 不放行，所以前端必须先拦
  yes(parseAssetIdFilter('0'), { ok: false, message: assetIdInvalidMessage() },
     '「0」被拒（后端 ge=1 不放行，前端先拦）')
  // 超出安全整数：后端列是 INT(32 位)，这种值本来就不存在
  yes(parseAssetIdFilter('99999999999999999999'), { ok: false, message: assetIdInvalidMessage() },
     '超出安全整数的值被拒（后端列是 INT，不可能有这么大）')
}

/* ===========================================================================
 * 4. 话术本身（占位符 / 空文案 / 与后端口径一致）
 * ========================================================================= */
console.log('\n== 4) 提示话术不能是占位符或空串 ==')
{
  yes(typeof assetIdInvalidMessage() === 'string' && assetIdInvalidMessage().length > 0, true,
     '话术是非空字符串')
  // ⚠️ 这一条挡住「先写个 TODO 占位，等下再补文案」这种半成品
  yes(/TODO|FIXME|待定|xxx/i.test(assetIdInvalidMessage()), false, '话术里没有 TODO/待定')
  // 话术要点名「资源 ID」，否则用户不知道自己哪个框填错了
  yes(assetIdInvalidMessage().includes('资源') && assetIdInvalidMessage().includes('ID'), true,
     '话术点明是「资源 ID」出了问题')
  // 两处非法必须给**同一句**话：两个页面各写一句就等于让用户看到两种说法
  yes(parseAssetIdFilter('abc').message === parseAssetIdFilter('-1').message, true,
     '所有非法输入共用同一句提示')
}

/* ===========================================================================
 * 5. assetKindParam —— 下拉值 → 后端枚举
 * ========================================================================= */
console.log('\n== 5) 类型筛选：空串映射成 null（不撞 Literal 的 422） ==')
{
  yes(assetKindParam('upload'), 'upload', 'upload 原样')
  yes(assetKindParam('url'), 'url', 'url 原样')
  // ⚠️ 核心一条：空串若原样发出去就是 `?kind=`，而 Literal 会给 422
  yes(assetKindParam(''), null, '空串 → null（不发该参数）')
  for (const raw of [null, undefined, 'ALL', 'local', 'IMAGE']) {
    yes(assetKindParam(raw), null, `「${String(raw)}」→ null`)
  }
}

/* ===========================================================================
 * 6. 选项表
 * ========================================================================= */
console.log('\n== 6) 类型下拉的三个选项（两个页面共用这一份） ==')
{
  yes(ASSET_KIND_OPTIONS.map((o) => o.value), ['', 'upload', 'url'], '恰有三个选项且顺序固定')
  yes(ASSET_KIND_OPTIONS.map((o) => o.labelKey),
    ['assetLibrary.kindAll', 'assetLibrary.kindUpload', 'assetLibrary.kindUrl'], '标签走目录键（切语言才跟着变）')
  // 每个选项的值都必须过得了 assetKindParam，否则点一下就 422
  for (const o of ASSET_KIND_OPTIONS) {
    yes(assetKindParam(o.value), o.value === '' ? null : o.value, `选项「${o.value}」可用`)
  }
  // 恰好两个「真」类型：与后端 Literal 的取值一一对应，加一个就要同步改后端
  yes(ASSET_KIND_OPTIONS.filter((o) => o.value !== '').length, 2, '真类型恰好两个（与后端 Literal 对齐）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')