/**
 * 写操作试运行的红色确认闸门 + 请求上下文采集。
 *
 * 从 DataBankDrawer 抽出来共用：数据银行抽屉的「试运行」和前后置步骤的
 * 「试运行这一步」是同一条破坏性路径，必须只有一份实现——两处各写一遍
 * 迟早会漏掉某处，而漏掉的后果是写操作不经确认直接落库。
 *
 * 规则（与后端 is_write + 写闸门一致）：
 * - 先调 COUNT 拿预估影响行数；COUNT 失败（如 INSERT / 多表更新）按未知处理
 * - 无 WHERE，或影响 > 1 行 → 弹红框确认；影响 1 行且有 WHERE → 免确认
 * - 用户点取消 → 返回 null，调用方必须真的不执行
 *
 * 采集请求上下文（2026-09-27）：参数化写入（`WHERE id = :request.query.id`）
 * 恰恰是最该被红框拦住的形态，而它按定义无法在界面上"试一下"——运行前
 * 没人给得出那个 id。ctx 由用户在运行时贴 JSON 提供（bankWriteGuard 的
 * promptRequestContext），前后端两端同一份。
 */
import { ElMessageBox } from 'element-plus'
import { countBankOperation, type BankOperation } from '@/api/bank'

/**
 * SQL 里是否**可能**有需要绑定值的占位（`:标识符.` 形态）。
 *
 * 唯一必须成立的不变量是【超集】：后端 sql_bind_placeholders 会认的占位，
 * 这里一定要问。多问一次的代价是用户看到一个可以留空的输入框；漏问一次的
 * 代价是用户被后端 400 堵死、而界面里**没有任何地方能填**。
 *
 * 也就是说这个判定**不是正确性依据**，只是"要不要问用户"的 UX 提示：
 * 真正判定缺哪个占位的是后端，猜错了它仍会 400 点名那个占位。
 *
 * 口径与后端 _BIND_RE/_BIND_RESPONSE_RE 对齐：冒号 + 标识符（首字符必须是
 * 字母/下划线）+ 点。段首限制成字母**不会漏问**——后端只认 :request. 与
 * :response. 两个前缀，都是字母开头。
 *
 * 仍然"偏宽"处：未知前缀（:Vars.x）、大小写不同（:Request.query.x）、
 * 拼错段名（:resp.onse.x）一律先问，后端说它不认也无妨（留空即可）。
 * 而 `12:30.00`（段首是数字）、注释里的 `: x.y`（冒号后有空格）不触发——
 * 这两类后端同样不认，多问纯属打扰。
 */
export function mayHaveBindPlaceholder(sql: string): boolean {
  return /:[A-Za-z_][A-Za-z0-9_]*\./.test(sql || '')
}

/** 从 SQL 里猜表名（点分段 `db`.`t` / db.t / t 整体吞掉）；猜不出给「未知表」 */
export function guessTableName(sql: string): string {
  const s = sql || ''
  const seg = '[`"]?[\\w]+[`"]?(?:\\.[`"]?[\\w]+[`"]?)?'
  const m = s.match(new RegExp(`\\b(?:update|delete\\s+from|insert\\s+into)\\s+(${seg})`, 'i'))
    || s.match(new RegExp(`from\\s+(${seg})`, 'i'))
  const name = (m?.[1] || '').replace(/[`"]/g, '')
  return name || '未知表'
}

export type RequestContextOutcome =
  /** SQL 里没有 `:x.` 形态：不必打扰用户，按无上下文试运行（与历史一致） */
  | { status: 'skip' }
  /** 用户填了（留空也算填：显式选了"不绑"，而不是"还没填"） */
  | { status: 'given'; ctx: Record<string, unknown> }
  /** 用户关掉了输入框 → 调用方必须中止，不要带着空 ctx 往下跑 */
  | { status: 'cancelled' }

/**
 * 解析用户在输入框里贴的请求上下文。纯函数（不碰 element-plus，可单测）。
 *
 * - 空 → { ok: true, ctx: {} }：显式选择"不绑"，不是错误（后端会点名缺哪个占位）
 * - 非法 JSON / 非对象（null、数组、0、false、"x"）→ { ok: false, error: 可操作提示 }
 *   **不静默吞**：静默放过等于让用户以为填好了，然后吃一个看不懂的 400/422
 */
export function parseRequestContextInput(
  raw: string,
): { ok: true; ctx: Record<string, unknown> } | { ok: false; error: string } {
  // String(...) 而非 (raw || '').trim()：后者对 123 这类真值非字符串会在
  // .trim() 上抛 TypeError（而 0/null 反而侥幸不抛，更难查）
  const s = String(raw ?? '').trim()
  if (!s) return { ok: true, ctx: {} }
  let parsed: unknown
  try {
    parsed = JSON.parse(s)
  } catch (e: any) {
    return { ok: false, error: `JSON 解析失败：${e?.message || e}` }
  }
  // 用 s 判空而不是 parsed：`0` / `false` / `""` 都能 JSON.parse 成功，但它们不是
  // 上下文对象，放行过去会被后端 pydantic 拒成 422（比就地提示难懂得多）
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { ok: false, error: '请求上下文必须是一个 JSON 对象，如 {"query": {"id": 1}}' }
  }
  return { ok: true, ctx: parsed as Record<string, unknown> }
}

/**
 * 让用户贴一份请求上下文 JSON（运行时输入，不落库）。
 *
 * 形态与后端 bind_sql_params 的 ctx 一致：query / headers / body / path /
 * method，另可选 response（试运行没有真实请求，:response.* 只能手填）。
 * 留空 = 不绑：交给后端判定，届时它会点名缺哪个占位。
 *
 * 输入框用的是 element-plus 现成能力（ElMessageBox.prompt + inputType:
 * 'textarea'，与 MatchCondRow 的正则测试同一形态），不自造组件。
 * 已知限制（2026-09-27 实测）：el-input 只接 type/placeholder/class，
 * 不透传 rows/autosize，所以多行框固定 ~52px 高（内容 136px，需内部滚动）。
 * 想变高得在全局样式里给 .el-message-box textarea 加 min-height——
 * 属 styles/theme.css，本次范围外，留给后续；粘贴 JSON 不受影响（粘进去即可）。
 */
export async function promptRequestContext(
  sql: string,
): Promise<RequestContextOutcome> {
  if (!mayHaveBindPlaceholder(sql)) return { status: 'skip' }
  const sample = JSON.stringify({ query: {}, headers: {}, path: '', method: 'GET' }, null, 2)
  let value: string
  try {
    ;({ value } = await ElMessageBox.prompt(
      'SQL 里有 :request.* 形式的绑定占位。试运行没有真实请求，'
      + '请贴一份请求上下文（JSON），形状如下；可以改成你实际的入参，'
      + '留空表示不提供上下文：\n'
      + sample,
      '请求上下文',
      {
        inputType: 'textarea',
        inputPlaceholder: sample,
        confirmButtonText: '用这份参数',
        cancelButtonText: '取消',
        // 解析失败就地提示并阻止提交（element-plus：返回字符串即报错）
        inputValidator: (v: string) => {
          const r = parseRequestContextInput(v)
          return r.ok ? true : r.error
        },
      },
    ))
  } catch {
    return { status: 'cancelled' }
  }
  // 走一遍纯函数而不是"假定 validator 拦住了"：万一它日后被改松，
  // 坏 ctx 也不会进请求体（宁可退化成"不绑"，让后端点名缺哪个占位）
  const parsed = parseRequestContextInput(value)
  return parsed.ok ? { status: 'given', ctx: parsed.ctx } : { status: 'given', ctx: {} }
}

/**
 * 写操作是否需要红框确认：is_write 且（无 WHERE 或影响 > 1 行）。
 * requestCtx 给了就带给 COUNT，红框里的行数才是"按这份参数"算出来的。
 */
export async function confirmWriteRun(
  projectId: number, row: BankOperation,
  requestCtx?: Record<string, unknown>,
): Promise<boolean> {
  const sql = row.sql_text || ''
  const hasWhere = /\bwhere\b/i.test(sql)
  let countText = '未知（该语句不支持行数预览，如 INSERT）'
  let needConfirm = true
  try {
    const { data } = await countBankOperation(projectId, row.id, requestCtx)
    // 带上参数时要说清这个数字是怎么来的，否则用户会以为红框在吓人
    countText = `${data.count} 行${requestCtx ? '（按你给的参数预览）' : ''}`
    needConfirm = !hasWhere || data.count > 1
  } catch {
    /* COUNT 失败（如 INSERT/多表更新 400，拦截器已提示）：行数未知，照样红框确认 */
  }
  if (!needConfirm) return true
  try {
    await ElMessageBox.confirm(
      `该操作将写入表 ${guessTableName(sql)}，预估影响 ${countText}${hasWhere ? '' : '（无 WHERE 条件）'}，确认执行？`,
      '写入确认',
      { type: 'error', confirmButtonText: '确认执行', cancelButtonText: '取消' },
    )
    return true
  } catch {
    return false
  }
}

/** 放行凭证：requestCtx 为 undefined = 按无上下文试运行（与历史调用一致） */
export interface OperationRunApproval {
  requestCtx: Record<string, unknown> | undefined
}

/**
 * 「试运行」前的统一入口：先采集 ctx，再过写闸门，返回放行凭证。
 * 返回 null = 用户取消，调用方必须真的不执行。
 *
 * 只读操作没有红框，但同样需要 ctx——否则参数化读操作在界面上照样没处填参数。
 * 写操作的红框闸门与表名猜测仍只有 confirmWriteRun 一份实现。
 */
export async function approveOperationRun(
  projectId: number, row: BankOperation,
): Promise<OperationRunApproval | null> {
  const prompt = await promptRequestContext(row.sql_text || '')
  if (prompt.status === 'cancelled') return null
  const requestCtx = prompt.status === 'given' ? prompt.ctx : undefined
  if (row.op_type === 'db_query' && row.is_write) {
    if (!(await confirmWriteRun(projectId, row, requestCtx))) return null
  }
  return { requestCtx }
}
