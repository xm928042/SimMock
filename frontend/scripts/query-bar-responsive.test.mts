import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const css = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
assert.match(css, /\.mp-query-body\s*\{[\s\S]*?display:\s*flex;[\s\S]*?flex-wrap:\s*wrap;/)
assert.match(css, /\.mp-grid\s*\{[\s\S]*?min-width:\s*0;[\s\S]*?display:\s*grid;/)
assert.match(css, /\.mp-grid\.mp-grid-fixed\s*\{\s*grid-template-columns:\s*repeat\(5, minmax\(0, 1fr\)\);/)
assert.match(css, /@container mp-page \(max-width:\s*1199px\)/)
assert.match(css, /@container mp-page \(max-width:\s*859px\)/)
assert.match(css, /@container mp-page \(max-width:\s*559px\)/)
assert.match(css, /\.mp-query-body\s*\{\s*flex-direction:\s*column;\s*align-items:\s*stretch;/)
assert.match(css, /\.mp-grid\.mp-grid-fixed\s*\{\s*grid-template-columns:\s*1fr;/)
assert.match(css, /\.mp-acts\s*\{\s*justify-content:\s*flex-start;/)
console.log('query-bar-responsive: wrapping, grid breakpoints and phone layout passed')
