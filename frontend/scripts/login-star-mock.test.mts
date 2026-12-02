import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import postcss from 'postcss'
import { createStarMockSession, type StarMockI18n, type StarMockPayload } from '../src/utils/loginStarMock.ts'

const I18N: StarMockI18n = {
  escaped: '# It slipped away...',
  almost: 'Just one more!',
  remaining: (n: number) => `Hit it ${n} more times to catch it`,
  caught: '# You caught me!',
  title: 'Too much free time?',
}

const FIXED_NOW = new Date('2026-12-02T01:45:00Z')

function stripSpans(html: string): string {
  return html.replace(/<span class="sj-[kvnbct]">|<\/span>/g, '')
}

function decodeEntities(s: string): string {
  return s
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&')
}

function toPlainText(html: string): string {
  return decodeEntities(stripSpans(html))
}

console.log('== 1) Diversity, anti-collision, and session randomness ==')
{
  const session = createStarMockSession(0x12345678)
  const samples: StarMockPayload[] = []
  for (let i = 0; i < 80; i++) {
    samples.push(session.generate({ id: i, kind: 'normal', taps: 0 }, I18N, { now: FIXED_NOW }))
  }

  const archetypes = new Set(samples.map((s) => s.archetype))
  assert.ok(archetypes.size >= 15, `expected >= 15 archetypes in 80 draws, got ${archetypes.size}`)

  const fmts = new Set(samples.map((s) => s.fmt))
  for (const required of ['JSON', 'XML', 'HTML', 'CSV', 'YAML', 'TEXT', 'HTTP', 'ASSET']) {
    assert.ok(fmts.has(required as StarMockPayload['fmt']), `missing native fmt ${required}`)
  }
  const futureCount = samples.filter((s) => ['GQL', 'SSE', 'WS', 'RPC'].includes(s.fmt)).length
  assert.ok(futureCount > 0 && futureCount < 40, `unexpected future protocol count: ${futureCount}`)

  for (let i = 1; i < 40; i++) {
    assert.notEqual(
      samples[i].archetype,
      samples[i - 1].archetype,
      `adjacent duplicate archetype at index ${i}: ${samples[i].archetype}`,
    )
  }
  for (let i = 2; i < 40; i++) {
    const same3 =
      samples[i].tone === samples[i - 1].tone && samples[i - 1].tone === samples[i - 2].tone
    assert.ok(!same3, `three consecutive identical tones at index ${i}: ${samples[i].tone}`)
  }

  const sA = createStarMockSession(0x11111111)
  const sB = createStarMockSession(0x22222222)
  const diffs = [0, 1, 2, 3, 4].filter((id) => {
    const a = sA.generate({ id, kind: 'normal', taps: 0 }, I18N, { now: FIXED_NOW })
    const b = sB.generate({ id, kind: 'normal', taps: 0 }, I18N, { now: FIXED_NOW })
    return a.archetype !== b.archetype || a.html !== b.html
  })
  assert.ok(diffs.length >= 4, 'different session seeds should produce different star payloads')
  console.log(`✓ diversity (${archetypes.size} archetypes), anti-collision, and session randomness passed`)
}

console.log('== 2) Value consistency, protocol validity, and XSS escaping ==')
{
  const session = createStarMockSession(0xabcdef01)
  const seen = new Map<string, number>()

  for (let i = 0; i < 240; i++) {
    const item = session.generate({ id: i, kind: 'normal', taps: 0 }, I18N, { now: FIXED_NOW })
    seen.set(item.archetype, (seen.get(item.archetype) ?? 0) + 1)

    // XSS check: only <span class="sj-[kvnbct]"> and </span> tags are allowed in html
    const stripped = stripSpans(item.html)
    assert.ok(!/[<>]/.test(stripped), `unescaped angle bracket in ${item.archetype}: ${stripped}`)

    const plain = toPlainText(item.html)

    if (item.fmt === 'JSON' || item.archetype === 'jsonrpc-resp') {
      const parsed = JSON.parse(plain) as Record<string, any>

      if (item.archetype === 'json-order') {
        const expectedItemsSum = parsed.items.reduce(
          (acc: number, it: { qty: number; unit_price: number }) => acc + it.qty * it.unit_price,
          0,
        )
        const scale = parsed.currency === 'JPY' ? 0 : 2
        assert.equal(Number(parsed.subtotal.toFixed(scale)), Number(expectedItemsSum.toFixed(scale)))
        assert.equal(
          Number(parsed.total.toFixed(scale)),
          Number((parsed.subtotal - parsed.discount + parsed.shipping).toFixed(scale)),
        )
        const nameSlug = String(parsed.buyer.name).toLowerCase().replace(/\s+/g, '.')
        assert.ok(String(parsed.buyer.email).startsWith(`${nameSlug}@`), 'buyer email must match buyer name')
      }

      if (item.archetype === 'json-page') {
        const expectedMore = parsed.page * parsed.per_page < parsed.total
        assert.equal(parsed.has_more, expectedMore)
        if (!expectedMore) assert.equal(parsed.next_cursor, null)
        else assert.ok(typeof parsed.next_cursor === 'string' && parsed.next_cursor.startsWith('cur_'))
      }

      if (item.archetype === 'json-batch') {
        assert.equal(parsed.succeeded + parsed.failed, parsed.total)
        if (parsed.failed === 0) {
          assert.equal(item.status, 200)
          assert.equal(parsed.errors.length, 0)
        } else {
          assert.equal(item.status, 207)
          assert.ok(parsed.errors.length > 0)
          for (const err of parsed.errors) {
            assert.ok(err.index >= 0 && err.index < parsed.total)
          }
        }
      }

      if (item.archetype === 'json-health') {
        const states = Object.values(parsed.checks).map((c: any) => c.state)
        if (states.includes('down')) {
          assert.equal(parsed.status, 'unhealthy')
          assert.equal(item.status, 503)
        } else if (states.includes('degraded')) {
          assert.equal(parsed.status, 'degraded')
          assert.equal(item.status, 200)
        } else {
          assert.equal(parsed.status, 'healthy')
          assert.equal(item.status, 200)
        }
      }

      if (item.archetype === 'json-oauth') {
        assert.equal(parsed.exp - parsed.iat, parsed.expires_in)
      }

      if (item.archetype === 'json-error') {
        if (item.status === 404) {
          assert.ok(item.path.endsWith(`/${parsed.resource_id}`))
        } else if (item.status === 429) {
          assert.equal(parsed.remaining, 0)
          assert.ok(parsed.retry_after > 0)
        } else if (item.status === 422) {
          assert.ok(Array.isArray(parsed.errors) && parsed.errors.length > 0)
        }
      }

      if (item.archetype === 'jsonrpc-resp') {
        assert.equal(parsed.jsonrpc, '2.0')
        const hasResult = 'result' in parsed
        const hasError = 'error' in parsed
        assert.notEqual(hasResult, hasError, 'JSON-RPC 2.0 result and error must be mutually exclusive')
      }
    }

    if (item.archetype === 'gql-resp') {
      const jsonPart = plain.replace(/^#[^\n]*\n/, '')
      const parsed = JSON.parse(jsonPart) as Record<string, any>
      assert.ok('data' in parsed)
    }

    if (item.archetype === 'xml-doc') {
      assert.ok(!plain.includes('""'), `double-quoted XML attribute found: ${plain}`)
      assert.ok(!plain.includes('2026-09-06'), `hardcoded date found in XML: ${plain}`)
    }

    if (item.archetype === 'csv-report') {
      const rows = plain.split('\n')
      if (rows[0].includes('p50_ms,p95_ms')) {
        for (const row of rows.slice(1)) {
          const cols = row.split(',')
          assert.ok(Number(cols[2]) < Number(cols[3]), `expected p50 < p95 in CSV: ${row}`)
        }
      }
      if (rows[0].includes('on_hand,reserved')) {
        for (const row of rows.slice(1)) {
          const cols = row.split(',')
          assert.ok(Number(cols[3]) <= Number(cols[2]), `expected reserved <= on_hand: ${row}`)
        }
      }
    }

    if (item.archetype === 'text-ops' && item.path === '/metrics') {
      const q50 = Number(/quantile="0\.50"\}\s+(\d+)/.exec(plain)?.[1])
      const q95 = Number(/quantile="0\.95"\}\s+(\d+)/.exec(plain)?.[1])
      const q99 = Number(/quantile="0\.99"\}\s+(\d+)/.exec(plain)?.[1])
      assert.ok(q50 < q95 && q95 < q99, `expected p50 < p95 < p99, got ${q50}, ${q95}, ${q99}`)
    }

    if (item.archetype === 'sse-stream' && item.path.includes('/jobs/')) {
      const pcts = [...plain.matchAll(/"pct":(\d+)/g)].map((m) => Number(m[1]))
      assert.equal(pcts.length, 3)
      assert.ok(pcts[0] < pcts[1] && pcts[1] < pcts[2] && pcts[2] === 100)
    }

    if (item.archetype === 'sse-stream' && item.path.includes('/chat/completions')) {
      const doneLine = plain.split('\n').find((l) => l.includes('finish_reason'))
      assert.ok(doneLine)
      const dataObj = JSON.parse(doneLine.replace(/^data:\s*/, ''))
      assert.equal(
        dataObj.usage.prompt_tokens + dataObj.usage.completion_tokens,
        dataObj.usage.total_tokens,
      )
    }
  }

  assert.equal(seen.size, 19, `expected all 19 archetypes covered in 240 draws, got ${seen.size}`)
  console.log('✓ all 19 archetypes validated for numerical/protocol coherence and XSS safety')
}

console.log('== 3) Runner easter egg progression ==')
{
  const session = createStarMockSession(0xdeadbeef)
  const tap1 = session.generate({ id: 99991, kind: 'runner', taps: 1 }, I18N, { now: FIXED_NOW })
  const tap2 = session.generate({ id: 99991, kind: 'runner', taps: 2 }, I18N, { now: FIXED_NOW })
  const tap3 = session.generate({ id: 99991, kind: 'runner', taps: 3 }, I18N, { now: FIXED_NOW })

  assert.equal(tap1.fmt, 'CHASE')
  assert.equal(tap1.status, 202)
  assert.ok(!tap1.achieve)
  assert.ok(toPlainText(tap2.html).includes('Just one more!'))
  assert.equal(tap3.status, 200)
  assert.equal(tap3.gold, true)
  assert.equal(tap3.achieve, true)
  assert.ok(toPlainText(tap3.html).includes('2026-12-02'))
  assert.ok(!toPlainText(tap3.html).includes('2026-09-06'))
  console.log('✓ runner progression and dynamic caught_at passed')
}

console.log('== 4) WCAG >= 4.5:1 contrast guard on LoginView star-tip palette ==')
{
  type RGB = [number, number, number]
  function parseColor(raw: string): { rgb: RGB; a: number } {
    const hex = /^#([0-9a-f]{6})$/i.exec(raw.trim())
    if (hex) {
      const h = hex[1]
      return {
        rgb: [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)],
        a: 1,
      }
    }
    const rgba = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)$/i.exec(raw.trim())
    assert.ok(rgba, `unsupported color format: ${raw}`)
    return {
      rgb: [Number(rgba[1]), Number(rgba[2]), Number(rgba[3])],
      a: rgba[4] !== undefined ? Number(rgba[4]) : 1,
    }
  }
  function blendOver(fg: { rgb: RGB; a: number }, bg: RGB): RGB {
    return [
      fg.rgb[0] * fg.a + bg[0] * (1 - fg.a),
      fg.rgb[1] * fg.a + bg[1] * (1 - fg.a),
      fg.rgb[2] * fg.a + bg[2] * (1 - fg.a),
    ]
  }
  function luminance(rgb: RGB): number {
    const lin = rgb.map((c) => {
      const v = c / 255
      return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
  }
  function contrast(a: RGB, b: RGB): number {
    const la = luminance(a)
    const lb = luminance(b)
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
  }

  const vue = readFileSync(new URL('../src/views/LoginView.vue', import.meta.url), 'utf8')
  const style = vue.slice(vue.indexOf('<style scoped>')).replace(/^<style scoped>/, '').replace(/<\/style>[\s\S]*$/, '')
  const root = postcss.parse(style)

  const rules = new Map<string, Record<string, string>>()
  root.walkRules((rule) => {
    const decls: Record<string, string> = {}
    rule.walkDecls((d) => {
      decls[d.prop.toLowerCase()] = d.value.trim()
    })
    for (const sel of rule.selectors) {
      rules.set(sel.trim(), { ...(rules.get(sel.trim()) ?? {}), ...decls })
    }
  })

  const tipDecls = rules.get('.star-tip')
  assert.ok(tipDecls?.background, '.star-tip background must exist')

  for (const pageBg of [[9, 14, 29], [255, 255, 255]] as RGB[]) {
    const tipSurface = blendOver(parseColor(tipDecls.background), pageBg)

    for (const tone of ['indigo', 'sky', 'slate', 'violet', 'emerald', 'amber']) {
      const decls = rules.get(`.star-tip-fmt.fmt-${tone}`)
      assert.ok(decls?.background && decls?.color, `missing .star-tip-fmt.fmt-${tone}`)
      const pillBg = blendOver(parseColor(decls.background), tipSurface)
      const pillFg = parseColor(decls.color).rgb
      const ratio = contrast(pillFg, pillBg)
      assert.ok(ratio >= 4.5, `.fmt-${tone} contrast ${ratio.toFixed(2)}:1 < 4.5:1`)
    }

    const goldFmt = rules.get('.star-tip.gold .star-tip-fmt')
    assert.ok(goldFmt?.background && goldFmt?.color)
    assert.ok(contrast(parseColor(goldFmt.color).rgb, parseColor(goldFmt.background).rgb) >= 4.5)

    const bannerDecls = rules.get('.star-tip-banner')
    assert.ok(bannerDecls?.color && bannerDecls?.background)
    const bannerFg = parseColor(bannerDecls.color).rgb
    for (const stop of ['#fbbf24', '#f59e0b']) {
      assert.ok(contrast(bannerFg, parseColor(stop).rgb) >= 4.5, `.star-tip-banner vs ${stop} < 4.5:1`)
    }

    const fgSelectors = [
      '.star-tip-path',
      '.star-tip-method',
      '.star-tip-method.m-post',
      '.star-tip-method.m-put',
      '.star-tip-method.m-delete',
      '.star-tip-method.m-ws',
      '.star-tip-status.st-ok',
      '.star-tip-status.st-info',
      '.star-tip-status.st-warn',
      '.star-tip-status.st-err',
      '.star-tip-body',
      '.star-tip-body :deep(.sj-k)',
      '.star-tip-body :deep(.sj-v)',
      '.star-tip-body :deep(.sj-n)',
      '.star-tip-body :deep(.sj-b)',
      '.star-tip-body :deep(.sj-t)',
      '.star-tip-body :deep(.sj-c)',
      '.star-tip-foot',
    ]
    for (const sel of fgSelectors) {
      const color = rules.get(sel)?.color
      assert.ok(color, `missing color for ${sel}`)
      const ratio = contrast(parseColor(color).rgb, tipSurface)
      assert.ok(ratio >= 4.5, `${sel} (${color}) contrast ${ratio.toFixed(2)}:1 < 4.5:1`)
    }
  }
  console.log('✓ all star-tip pill, method, status, and syntax colors meet WCAG >= 4.5:1')
}
