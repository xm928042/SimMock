/**
 * 写操作试运行的红色确认闸门。
 *
 * 从 DataBankDrawer 抽出来共用：数据银行抽屉的「试运行」和前后置步骤的
 * 「试运行这一步」是同一条破坏性路径，必须只有一份实现——两处各写一遍
 * 迟早会漏掉某处，而漏掉的后果是写操作不经确认直接落库。
 *
 * 规则（与后端 is_write + 写闸门一致）：
 * - 先调 COUNT 拿预估影响行数；COUNT 失败（如 INSERT / 多表更新）按未知处理
 * - 无 WHERE，或影响 > 1 行 → 弹红框确认；影响 1 行且有 WHERE → 免确认
 * - 用户点取消 → 返回 false，调用方必须真的不执行
 */
import { ElMessageBox } from 'element-plus'
import { countBankOperation, type BankOperation } from '@/api/bank'

/** 从 SQL 里猜表名（点分段 `db`.`t` / db.t / t 整体吞掉）；猜不出给「未知表」 */
export function guessTableName(sql: string): string {
  const s = sql || ''
  const seg = '[`"]?[\\w]+[`"]?(?:\\.[`"]?[\\w]+[`"]?)?'
  const m = s.match(new RegExp(`\\b(?:update|delete\\s+from|insert\\s+into)\\s+(${seg})`, 'i'))
    || s.match(new RegExp(`from\\s+(${seg})`, 'i'))
  const name = (m?.[1] || '').replace(/[`"]/g, '')
  return name || '未知表'
}

/** 写操作是否需要红框确认：is_write 且（无 WHERE 或影响 > 1 行） */
export async function confirmWriteRun(
  projectId: number, row: BankOperation,
): Promise<boolean> {
  const sql = row.sql_text || ''
  const hasWhere = /\bwhere\b/i.test(sql)
  let countText = '未知（该语句不支持行数预览，如 INSERT）'
  let needConfirm = true
  try {
    const { data } = await countBankOperation(projectId, row.id)
    countText = `${data.count} 行`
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
