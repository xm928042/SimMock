/**
 * Selection → regex derivation (utils/pickRule.ts).
 */
export default {
  selEmpty: 'The selection is empty, so no regex can be derived',
  selTooLong: 'The selection is too long for a regex (limit {max} characters)',
  verifyEmpty: 'The derived regex is empty, so it cannot be used; re-box the text or write the regex by hand',
  verifySyntax:
    'The derived regex has invalid syntax and cannot be verified, so derivation was abandoned; write the regex by hand',
  verifyTooDeep:
    'The derived regex nests too deeply to verify, so derivation was abandoned; write the regex by hand',
  verifyNoMatch:
    'The derived regex does not match this value, so derivation was abandoned; re-box the text or write the regex by hand',
  verifyMismatch:
    'The derived regex captured something other than the boxed text (got “{got}”), so derivation was abandoned; re-box the text, or switch to “Exact” mode',
}
