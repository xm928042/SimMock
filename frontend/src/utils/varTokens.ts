// frontend/src/utils/varTokens.ts
export interface VarSpan { open: number; end: number; inner: string; closed: boolean }
export type VarKind = 'function' | 'bank' | 'bank-missing' | 'project' | 'request' | 'faker' | 'path' | 'plain' | 'unknown' | 'unclosed';

/** 与后端 _scan_placeholders 同语义：括号配对扫描（`{` 进栈/`}` 出栈），跳过引号内括号，`$${` 为转义字面量。
 * 唯一有意分歧：未闭合时后端按字面量跳过并继续向后扫描（可能渲染后方合法占位符），
 * 前端为提示明确起见标整段红并截断（保守红，R2-D4 备注）。 */
export function scanVarSpans(text: string): VarSpan[] {
  const out: VarSpan[] = [];
  let i = 0;
  while (i < text.length) {
    // $${ → 转义字面量 ${，不产出 span（后端 expr=None 同语义）
    if (text.startsWith('$${', i)) { i += 3; continue; }
    if (!text.startsWith('${', i)) { i++; continue; }
    const open = i;
    let depth = 1, j = open + 2, inS = false, inD = false;
    while (j < text.length && depth > 0) {
      const ch = text[j];
      if (inS) { if (ch === '\\') j++; else if (ch === "'") inS = false; }
      else if (inD) { if (ch === '\\') j++; else if (ch === '"') inD = false; }
      else if (ch === "'") inS = true;
      else if (ch === '"') inD = true;
      else if (ch === '{') depth++;
      else if (ch === '}') depth--;
      j++;
    }
    if (depth === 0) { out.push({ open, end: j, inner: text.slice(open + 2, j - 1), closed: true }); i = j; }
    else { out.push({ open, end: text.length, inner: text.slice(open + 2), closed: false }); break; }
  }
  return out;
}

export interface ClassifyCtx { functions: Set<string>; bankVars: Set<string> }

/** 自动识别守卫（与后端 _header_expr_known / 手册 §6.2 三方对账，R2 契约审计）：
 * 已知函数 / vars.bank.(存在) / vars.global.（规范名）/ vars.project.（deprecated 别名）/
 * request. / faker. / path. 判可渲染；vars.bank.缺失名判 bank-missing，其余 unknown（当纯文本）。 */
export function classifyInner(inner: string, ctx: ClassifyCtx): VarKind {
  const s = inner.trim();
  if (!s) return 'unknown';
  if (s.startsWith('vars.bank.')) return ctx.bankVars.has(s.slice('vars.bank.'.length)) ? 'bank' : 'bank-missing';
  // vars.global 是 2026-10-12 迁移后的规范名，与 vars.project 同值；
  // 复用 'project' 这个 kind（同色同渲染），不新增 kind。
  if (s.startsWith('vars.project.') || s.startsWith('vars.global.')) return 'project';
  const m = /^(request|faker|path)\./.exec(s);
  if (m) return m[1] as VarKind;
  // R2-D1（第二轮手册审计）：裸函数名（无括号调用）后端判未知→字面透出，
  // 前端必须同口径（名后紧跟 `(` 才算 function），否则“着色可渲染实际不渲染”。
  const fn = /^([a-zA-Z_][a-zA-Z0-9_]*)\s*\(/.exec(s)?.[1] ?? '';
  if (fn && ctx.functions.has(fn)) return 'function';
  return 'unknown';
}

/** 后端/前端共用的渲染资格判断：仅 function/bank/project/request/faker/path 可渲染，bank-missing/unknown/unclosed/plain 不可（含未闭合直接不可）。 */
export function shouldRender(span: VarSpan, ctx: ClassifyCtx): boolean {
  if (!span.closed) return false;
  const k = classifyInner(span.inner, ctx);
  return k === 'function' || k === 'bank' || k === 'project' || k === 'request' || k === 'faker' || k === 'path';
}
