// frontend/src/utils/varTokens.ts
export interface VarSpan { open: number; end: number; inner: string; closed: boolean }
export type VarKind = 'function' | 'bank' | 'bank-missing' | 'request' | 'faker' | 'path' | 'plain' | 'unknown' | 'unclosed';

/** 与 TemplateEditor.refreshVarDecorations 同算法：括号配对扫描，跳过引号内 }，未闭合标 unclosed。 */
export function scanVarSpans(text: string): VarSpan[] {
  const out: VarSpan[] = [];
  let i = 0;
  while (i < text.length) {
    const open = text.indexOf('${', i);
    if (open < 0) break;
    let depth = 1, j = open + 2, inS = false, inD = false;
    while (j < text.length && depth > 0) {
      const ch = text[j];
      if (inS) { if (ch === '\\') j++; else if (ch === "'") inS = false; }
      else if (inD) { if (ch === '\\') j++; else if (ch === '"') inD = false; }
      else if (ch === "'") inS = true;
      else if (ch === '"') inD = true;
      else if (ch === '$' && text[j + 1] === '{') { depth++; j++; }
      else if (ch === '}') depth--;
      j++;
    }
    if (depth === 0) { out.push({ open, end: j, inner: text.slice(open + 2, j - 1), closed: true }); i = j; }
    else { out.push({ open, end: text.length, inner: text.slice(open + 2), closed: false }); break; }
  }
  return out;
}

export interface ClassifyCtx { functions: Set<string>; bankVars: Set<string> }

/** 自动识别守卫：仅已知函数 / vars.bank.(存在) / request. / faker. / path. 判可渲染；vars.bank.缺失名判 bank-missing，其余 unknown（当纯文本）。 */
export function classifyInner(inner: string, ctx: ClassifyCtx): VarKind {
  const s = inner.trim();
  if (!s) return 'unknown';
  if (s.startsWith('vars.bank.')) return ctx.bankVars.has(s.slice('vars.bank.'.length)) ? 'bank' : 'bank-missing';
  const m = /^(request|faker|path)\./.exec(s);
  if (m) return m[1] as VarKind;
  const fn = /^[a-zA-Z_][a-zA-Z0-9_]*/.exec(s)?.[0] ?? '';
  if (fn && ctx.functions.has(fn)) return 'function';
  return 'unknown';
}

/** 后端/前端共用的渲染资格判断：仅 function/bank/request/faker/path 可渲染，bank-missing/unknown/unclosed/plain 不可（含未闭合直接不可）。 */
export function shouldRender(span: VarSpan, ctx: ClassifyCtx): boolean {
  if (!span.closed) return false;
  const k = classifyInner(span.inner, ctx);
  return k === 'function' || k === 'bank' || k === 'request' || k === 'faker' || k === 'path';
}
