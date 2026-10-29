/**
 * 放大窗口 / 代码框的**格式化**纯函数（2026-10-12）。
 *
 * 为什么抽出来：原先这份逻辑内联在 `ExampleEditor.vue::onFormatBody` 里，而
 * 仓库的测试运行器**无法 import .vue**（没有 SFC 编译链），于是
 * 「把短路条件 `|| RESP_FORMAT_TO_CT[fmt]` 去掉」那条变异全绿逃逸过。抽成纯函数
 * 后值断言盯得住，也才能让另外三处放大窗口（BankOpDialog / ProjectVarsView /
 * DataBankDrawer）复用**同一份**口径，而不是各写一遍 `JSON.stringify(..., null, 2)`
 * —— 那种副本一多就开始漂（比如一处失败时 toast、另一处静默）。
 *
 * ⚠️ 格式化是**纯文本变换**，不调后端、不发请求。模板表达式 `${...}` 会让
 * `JSON.parse` 失败，那时**不报错**：退化成「去首尾空白」并告诉用户原因。
 * 把用户辛辛苦苦写的模板改成解析错误的样子，比不格式化坏得多。
 *
 * ⚠️ 成功文案统一是「已格式化」，**不点名 JSON/XML/HTML**（2026-10-12 用户要求）。
 * 理由：同一个「✎格式化」按钮在 BankOpDialog 里要服务 SQL/Body/Headers/URL 四种
 * 字段、在变量值那儿又要服务 JSON/XML/纯文本，点名某一种格式在别的调用方就是错的
 * （弹一个「JSON 已格式化」而用户按的是 SQL，等于告诉他「你的 SQL 是 JSON」）。
 * 想知道「刚才按的是什么规则」看按钮所在的卡，不让 toast 复述一遍。
 */
// ⚠️ 本模块原本**只有 type import**。唯一新增的运行时依赖是 i18n 单例（与
// utils/assetLibrary.ts / importRequest.ts 同款），因为结果提示要跟语言走；
// 三条腿（保精度 JSON 美化 / XML 美化 /
// SQL 美化）由调用方经 `FormatHelpers` 传进来，理由是三个都各有理由不静态引入：
//   · prettyJson 在 utils/jsonPretty.ts（自己无依赖，但让调用方传可保持对称 + 可 stub）
//   · formatXml 在 utils/highlight.ts —— **拖着高亮依赖**，只用 JSON 档的调用方不该付
//   · formatSql 在 utils/sqlFormat.ts —— 拖着 Monaco tokenizer
// 早先这里静态引入过，代价是 TS5097（tsconfig 没开 allowImportingTsExtensions，
// src/ 内不能带 .ts 后缀）与 node 跑单测时解析不到无后缀路径，两个都得绕。
// 类型 import 会被编译擦除，两个问题一起消失。
import type { KeywordPredicate, SqlFormatOutcome } from './sqlFormat'

/**
 * 格式种类。与响应模板编辑器的 response_format 同口径，另加 `sql`。
 *
 * `sql` 单独一档而不是塞进 text：SQL 有真正的结构化美化（关键字大写 + 按括号深度
 * 缩进），而 text 档只去首尾空白。混在一起会让「SQL 放大编辑」里的 ✎ 变成假的。
 */
export type CodeFormatKind = 'json' | 'xml' | 'html' | 'text' | 'sql'

export interface FormatResult {
  /**
   * 结果文本。
   *
   * ⚠️ 这里**没有** "其实没美化" 的布尔字段。早先有一个 `formatted`，结果它既不可信
   * （裸数字 / 降级路径都返回过 true 而文本没变）又全仓无人消费，只制造"报了成功却
   * 一字未动"的错觉。删掉它：用户点的是「格式化」这个动作，文本变成什么样是看得见
   * 的，不需要第二个信号。该说的一句由 `level` 表达。
   */
  text: string
  /** 给用户看的一句话 */
  message: string
  /** 消息级别：warning 只在该说的时候出现（SQL 结构坏了、内容为空） */
  level: 'success' | 'warning'
}

/**
 * 按种类格式化一段代码文本。
 *
 * 输入为空/全空白时返回原文 + `level:'warning'`（消息「内容为空」），由调用方决定提
 * 不提示（三处的口径不一致：ExampleEditor 保存时静默、弹窗里要 toast）。
 */
/**
 * 整个字符串是不是**一个** JSON number 字面量（`123` / `-4.5` / `1e9` / `0.5`）。
 *
 * 为什么单列这一条：这种输入是**合法 JSON**，`JSON.parse` 不报错，于是会被当成
 * JSON 美化 —— 而 `JSON.stringify(JSON.parse(n))` 这一趟会按 IEEE 754 双精度重排，
 * 超长整数**变成科学计数法、低位被抹平**：
 *
 *   `1231123123123123123123` → `1.231123123123123e+21`
 *
 * 用户看到的数字已经被悄悄改坏了，而他只是想"格式化一下"。所以纯数字一律按 text
 * 档处理（只去首尾空白，逐字保留）—— 2026-10-12 用户原话"纯数字当 text 进行"。
 *
 * ⚠️ 判据必须**锚定首尾**：`{"a":1}` 里也有数字，但它是对象不是裸数字，不能被这条拦下。
 *
 * 导出的原因：`ExampleEditor.onFormatBody`（响应模板编辑器）与
 * `BankOpDialog.onFormat`（操作编辑的 Body/Headers）有**完全相同**的
 * parse→stringify 路径，也全都没防这一条（2026-10-12 实测三处都能复现）。
 * 它们复用一个判定函数，而不是各抄一份正则 —— 抄的那份早晚忘了同步。
 */
export function isBareNumber(s: string): boolean {
  return /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(s.trim())
}

/**
 * 三条"腿"由调用方注入。见文件头关于零运行时依赖的说明。
 *
 * ⚠️ `prettyJson` 是**保精度**的 JSON 美化（`utils/jsonPretty.ts`）。不要传
 * `JSON.stringify(JSON.parse(x), null, 2)` —— 那正是本模块要防的科学计数法来源。
 */
export interface FormatHelpers {
  prettyJson: (s: string) => string
  formatXml: (s: string) => string
  formatSql: (sql: string, keyword?: KeywordPredicate) => SqlFormatOutcome
}

import { i18n } from '../locales/index.ts'

/**
 * 取译文。**调用时**取（不是模块级常量）：常量在 import 时求值一次，切语言会冻结。
 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

export function formatCodeText(
  input: string,
  kind: CodeFormatKind,
  helpers: FormatHelpers,
): FormatResult {
  const body = input ?? ''
  if (!body.trim()) {
    return { text: body, message: tr('codeFormat.empty'), level: 'warning' }
  }
  try {
    if (kind === 'json') {
      // ⚠️ 裸数字优先短路（见 isBareNumber 的注释）：不短路就会被 JSON 美化，
      //    而那一趟会把 20 位以上的整数变成科学计数法。
      if (isBareNumber(body)) {
        return {
          text: body.trim(),
          message: tr('codeFormat.done'),
          level: 'success',
        }
      }
      // 先验合法性：解析成功才走美化，失败的大多数情况是文本里带 ${...} 模板表达式
      // —— 那不是错误，是不能解析而已（按用户要求这种不当成失败，退化成 text 档）。
      // ⚠️ 这里 parse 一次、prettyJsonLossless 内部又校验一次，看着重复，但两次
      //    职责不同：**这一次决定走哪条分支**（美化 vs 降级），里面那次是扫描器的
      //    自我保护（扫坏了别把用户内容改坏）。省掉这一次，降级分支就永远进不去。
      try {
        // ⚠️ 不用 JSON.stringify(JSON.parse(x), null, 2)：那一趟按 IEEE 754 重排，
        //    20 位以上的整数会变成科学计数法（`1231123123123123123123` → `1.23e+21`），
        //    **对象里的长数字也一样中招**（用户 2026-10-12 实测：RESULTMSG）。
        //    改走纯文本扫描的保精度美化器，数字字面量原样复制。
        JSON.parse(body.trim()) // 验合法性（结果不用，只为决定分支）
        return {
          text: helpers.prettyJson(body.trim()),
          message: tr('codeFormat.done'),
          level: 'success',
        }
      } catch {
        // 不是标准 JSON（多半是文本里带 ${} 模板表达式，也可能本来就是一段纯文本）。
        // 2026-10-12 二轮按用户要求：**不当成失败**，退化成 text 档（去首尾空白）
        // 并报成功 —— 用户点的是「格式化」这个动作，不是「必须是 JSON」。
        // 弹一个「不是合法 JSON」的警告是在教他什么叫合法 JSON，对"只想看全/收整一下"
        // 的人是噪音。真想看解析错误的地方，那是模板编辑器的实时预览该管的事。
        return {
          text: body.trim(),
          message: tr('codeFormat.done'),
          level: 'success',
        }
      }
    }
    if (kind === 'xml' || kind === 'html') {
      // 复用 formatXml：叶子节点合并一行，不断开 <code>0</code> 这类行内元素。
      // HTML 走同一份（它含空元素处理），不另写一套。
      return {
        text: helpers.formatXml(body),
        message: tr('codeFormat.done'),
        level: 'success',
      }
    }
    if (kind === 'sql') {
      const r = helpers.formatSql(body)
      if (!r.ok) {
        // 括号/引号未闭合：**一个字都不动**，只告诉用户原因。重排一条坏 SQL
        // 可能把它改成另一条能跑的语句，那比不格式化坏得多。
        return { text: body, message: r.error, level: 'warning' }
      }
      return { text: r.text, message: tr('codeFormat.done'), level: 'success' }
    }
    return {
      text: body.trim(),
      message: tr('codeFormat.done'),
      level: 'success',
    }
  } catch (e: unknown) {
    const msg = e instanceof Error ? e.message : String(e)
    return { text: body, message: tr('codeFormat.failed', { msg }), level: 'warning' }
  }
}
