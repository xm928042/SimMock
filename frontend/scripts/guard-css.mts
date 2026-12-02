/**
 * 守卫共用的 CSS 规则读取（2026-11-17）。
 *
 * 抽出来的原因：AppShell 与两个面板页的「不参与挤压」缺陷是同一类，
 * 三处守卫都要按选择器取规则体。各写一份解析器必然漂移（本项目老教训），
 * 所以只留这一份。
 *
 * 只做一件事：把 CSS 文本解析成「选择器 → 声明体」，支持 @media 下钻、
 * 跳过块注释。同选择器出现多次时，后者覆盖前者 —— 与浏览器级联一致
 * （本仓库没有同选择器分片写法；真有的话应报出来而不是静默合并）。
 */
export interface CssRule {
  selector: string
  body: string
  media: boolean
}

export function cssRules(css: string): CssRule[] {
  const out: CssRule[] = []
  const text = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const scan = (s: string, inMedia: boolean) => {
    let i = 0
    while (i < s.length) {
      const brace = s.indexOf('{', i)
      if (brace < 0) break
      const selector = s.slice(i, brace).trim()
      let depth = 0
      let j = brace
      for (; j < s.length; j++) {
        if (s[j] === '{') depth++
        else if (s[j] === '}') {
          depth--
          if (depth === 0) break
        }
      }
      const body = s.slice(brace + 1, j)
      if (selector.startsWith('@')) {
        scan(body, true)
      } else {
        out.push({ selector: selector.replace(/\s+/g, ' '), body, media: inMedia })
      }
      i = j + 1
    }
  }
  scan(text, false)
  return out
}

/** 顶层（非 @media）里唯一一条该选择器的规则体；不存在返回空串。 */
export function topRule(css: string, selector: string): string {
  const want = selector.replace(/\s+/g, ' ')
  const hits = cssRules(css).filter((r) => !r.media && r.selector === want)
  return hits.length ? hits[hits.length - 1].body : ''
}
