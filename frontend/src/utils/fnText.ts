/**
 * 函数元数据的**取文案**入口（后端 `/template/functions` 的 408 条）。
 *
 * ## 为什么要有这个文件
 * 一条函数元数据带两份说明：`description`（中文，永远有）与 `description_en`
 * （英文，可能缺失）。取哪份是**同一个判据**，被四处消费：
 *   - `utils/tplCompletionProvider.ts` 编辑器补全的 documentation 与签名
 *   - `components/workbench/FunctionLibrary.vue` 函数库面板的名称/签名/说明行
 *   - `components/workbench/VarInput.vue` 变量输入的补全头
 *   - （后端）`manual.py` 的 `list_functions()` 出口
 * 各处各写一遍就会漂移 —— 这里只写一遍。
 *
 * 名称与签名同样需要这一层（2026-10-30 用户截图 #18）：指令类条目的中文占位符
 * （`<字段>` / `变量名` / `次数表达式`）会原样出现在英文界面的卡片标题与签名行。
 *
 * ## 判据（与设置项的 `label_en` 完全一致）
 * `locale === 'en' && 英文非空` 才用英文；否则回落中文。
 * **不能用「键存在」当判据**：后端批量生成时会写出空串（`label_en or label`
 * 那条回落就是这么来的），空串渲染出来是一片空白，比中文更像 bug。
 *
 * ## 为什么放在 utils 而不是 composable
 * `tplCompletionProvider.ts` 在纯 node 环境里被 `scripts/tpl-completion*.test.mts`
 * 直接 import —— 它不能依赖组件上下文（`useI18n()` 只能在 setup 里调）。
 * 所以这里读**全局实例** `i18n.global.locale.value`：在渲染期读 ref 同样是响应式的，
 * 切语言会重渲染，不需要重新拉一次 `/template/functions`。
 */
import { i18n } from '@/locales/index.ts'
import type { FunctionMeta } from '@/api/template'

/**
 * 按当前语言二选一。
 *
 * 「没提供」的判据是**空或全空白**，不是「键不存在」：后端批量生成时会写出
 * 空串（`label_en or label` 那条回落就是这么来的），上游脏数据还可能是几个
 * 空格。两种都渲染成一片空白 —— 比显示中文更像 bug，所以一律回落。
 */
export function localizedText(zh: string, en?: string): string {
  return i18n.global.locale.value === 'en' && en && en.trim() ? en : zh
}

/** 取一条函数说明的当前语言版本。缺英文 / 英文是空串时回落中文。 */
export function fnDescriptionOf(
  f: Pick<FunctionMeta, 'description' | 'description_en'>,
): string {
  return localizedText(f.description, f.description_en)
}

/** 取一条函数的**名称**当前语言版本（指令类条目的名称含中文占位符）。 */
export function fnNameOf(f: Pick<FunctionMeta, 'name' | 'name_en'>): string {
  return localizedText(f.name, f.name_en)
}

/** 取一条函数的**签名**当前语言版本（中文占位符如 `<字段>` / `变量名`）。 */
export function fnSignatureOf(
  f: Pick<FunctionMeta, 'signature' | 'signature_en'>,
): string {
  return localizedText(f.signature, f.signature_en)
}
