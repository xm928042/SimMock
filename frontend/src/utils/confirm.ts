/**
 * 统一封装 ElMessageBox.confirm 的取消路径：
 * 返回 true=确认执行；false=用户取消（内部消化，避免 unhandled rejection）。
 */
import { ElMessageBox } from 'element-plus'
import { i18n } from '../locales/index.ts'

/** 取译文。调用时取（不是模块级常量）：常量会冻结语言。 */
const tr = (key: string): string => i18n.global.t(key) as string

export async function confirmAction(message: string, title = tr('common.confirmTitle')): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, title, { type: 'warning' })
    return true
  } catch {
    return false
  }
}
