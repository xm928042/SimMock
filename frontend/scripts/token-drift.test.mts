import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const css = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const root = css.match(/:root\s*\{([\s\S]*?)\n\}/)
assert.ok(root, 'theme.css must define the global token root')
const declarations = [...root[1].matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)]
const names = declarations.map(([, name]) => name)
assert.ok(names.length >= 40, 'global design token inventory unexpectedly shrank')
assert.equal(new Set(names).size, names.length, 'global custom property names must be unique')
for (const [, name, value] of declarations) {
  assert.ok(name.startsWith('--'), `invalid custom property: ${name}`)
  assert.ok(value.trim().length > 0, `empty token value: ${name}`)
}
const declared = new Set(names)
for (const [, reference] of css.matchAll(/var\((--mp-[\w-]+)/g)) {
  assert.ok(declared.has(reference), `referenced MockPlatfrom token is undeclared: ${reference}`)
}
for (const [elementToken, platformToken] of [
  ['--el-color-primary', '--mp-color-primary'],
  ['--el-text-color-primary', '--mp-color-text-primary'],
  ['--el-text-color-regular', '--mp-color-text-regular'],
  ['--el-text-color-secondary', '--mp-color-text-secondary'],
  ['--el-border-color', '--mp-color-border'],
  ['--el-border-radius-base', '--mp-radius-sm'],
]) {
  assert.ok(css.includes(`${elementToken}: var(${platformToken})`))
}
console.log('token-drift: unique declarations, references and Element Plus mappings passed')
