import { readFileSync } from 'node:fs'

const FIND_SECTION_HEADERS_SUFFIX = 'vs/editor/common/services/findSectionHeaders.js'
const MARK_REGEX_PATTERN = /const\s+markRegex\s*=\s*new\s+RegExp\(\s*'\\\\bMARK:\\\\s\*\(\.\*\)\$'\s*,\s*'d'\s*\)\s*;/
const MATCH_INDICES_PATTERN =
  /const\s+column\s*=\s*match\.indices\[1\]\[0\]\s*\+\s*1\s*;\s*\r?\n\s*const\s+endColumn\s*=\s*match\.indices\[1\]\[1\]\s*\+\s*1\s*;/

/**
 * Remove ES2022 RegExp `d` flag (`hasIndices`) from Monaco's findSectionHeaders.js
 * so Monaco loads cleanly on Chromium 87 (V8 8.7.220.31) without throwing
 * `SyntaxError: Invalid flags supplied to RegExp constructor 'd'`.
 */
export function patchMonacoFindSectionHeaders(code) {
  let replacedRegex = false
  let replacedIndices = false

  let out = code.replace(MARK_REGEX_PATTERN, () => {
    replacedRegex = true
    return "const markRegex = new RegExp('\\\\bMARK:\\\\s*(.*)$');"
  })

  out = out.replace(MATCH_INDICES_PATTERN, () => {
    replacedIndices = true
    return [
      'const groupStart = match.index + match[0].length - match[1].length;',
      '        const column = groupStart + 1;',
      '        const endColumn = groupStart + match[1].length + 1;',
    ].join('\n')
  })

  if (!replacedRegex || !replacedIndices || /,\s*['"][^'"]*d[^'"]*['"]\s*\)/.test(out) || /\.indices\b/.test(out)) {
    throw new Error(
      `[monacoCompat] Failed to patch ${FIND_SECTION_HEADERS_SUFFIX} for Chrome 87 compatibility`,
    )
  }

  return out
}

function isFindSectionHeadersPath(id) {
  return id.split('?', 1)[0].replace(/\\/g, '/').endsWith(FIND_SECTION_HEADERS_SUFFIX)
}

export function monacoChrome87CompatPlugin() {
  return {
    name: 'simmock-monaco-chrome87-compat',
    enforce: 'pre',
    transform(code, id) {
      if (!isFindSectionHeadersPath(id)) return null
      return {
        code: patchMonacoFindSectionHeaders(code),
        map: null,
      }
    },
  }
}

export function monacoChrome87EsbuildPlugin() {
  return {
    name: 'simmock-monaco-chrome87-compat-esbuild',
    setup(build) {
      build.onLoad(
        { filter: /vs[\\/]editor[\\/]common[\\/]services[\\/]findSectionHeaders\.js$/ },
        (args) => ({
          contents: patchMonacoFindSectionHeaders(readFileSync(args.path, 'utf8')),
          loader: 'js',
        }),
      )
    },
  }
}
