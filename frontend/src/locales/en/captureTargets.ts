/**
 * "Regex only" path checks (utils/captureTargets.ts).
 */
export default {
  regexEmpty: 'The derived regex is empty, so it cannot be used',
  regexSyntax:
    'The derived regex has invalid syntax — check the parentheses, brackets, quantifiers and group names',
  regexTooDeep: 'The derived regex nests too deeply; simplify it and try again',
  evalFailed: 'Evaluation failed',
  crossLineNoPath:
    'The selection spans several values, so nothing can be derived. This row has no path (with a bare regex you can box across lines over the whole body) — clear the path field, or box inside a single value, or click the value to backfill it whole',
  crossLineWithPath:
    'The selection spans several values, so nothing can be derived: this row’s path is “{path}”, and a regex only runs on the value that path yields, so the box must stay inside one value. Two ways out: (1) clear the path field to switch to “regex only”, which can box across lines over the whole body; (2) keep the path and box inside a single value, or click the value to backfill it whole',
}
