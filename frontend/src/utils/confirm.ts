/**
 * 统一封装 ElMessageBox.confirm 的取消路径：
 * 返回 true=确认执行；false=用户取消（内部消化，避免 unhandled rejection）。
 */
import { ElMessageBox } from 'element-plus'

export async function confirmAction(message: string, title = '操作确认'): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, title, { type: 'warning' })
    return true
  } catch {
    return false
  }
}
