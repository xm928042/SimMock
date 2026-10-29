/**
 * Pickable body box: the note bar's derivation state, mode switch, and every
 * "why this selection yields no regex" explanation. These are the last-resort
 * messages — none of them may fail silently.
 */
export default {
  // ---- Note bar ----
  docTarget: 'Applies to: the whole canonical body',
  selectedLabel: 'Selected',
  prefixLabel: 'Prefix',
  none: '(none)',
  modeLabel: 'Mode',
  shape: 'Lenient',
  shapeTip: 'Lenient: wraps the whole run of similar characters and matches with a character class. Use it when the token changes every time (JWT, timestamp)',
  literal: 'Exact',
  literalTip: 'Exact: locks the boxed text character by character. Use it when the value is fixed; it is also the only option for run-together data without separators (e.g. AV123IBV123I)',
  derivedRegex: 'Derived regex',
  guess: 'guessed',
  guessTip: 'A boxed regex can guess wrong: the same text appearing several times in the result cannot be told apart',
  testFirst: 'Test this regex first; it can only be applied once it passes',
  test: 'Test',
  apply: 'Apply',
  wholeValue: 'Use whole value',
  empty: '(empty)',

  // ---- Derivation failures: reason + next step ----
  failNext: '; you can also box the whole value, or click the value to backfill it as a whole',
  lineNotSource: 'This line is shown as raw text, so its coordinates do not map back to the source body',
  displayMismatch: 'The selection is re-laid-out display text, not the original text',
  emptySelection: 'The selection is empty, so nothing can be derived',
  notString: 'This value is not a string, so no substring can be derived (numbers/booleans/null have no substring to extract)',
  renderedMismatch: 'This value’s display text does not match its raw value',
  invalidJsonFragment: 'The selection starts at the opening quote or cuts through a quote/escape, so it is not a valid JSON fragment',
  escapeBoundary: 'The selection cuts through an escape sequence and cannot be mapped back to the raw value',
  decodeMismatch: 'The selection does not match the raw value',
  truncatedDragOff: 'The body is truncated, so drag-derivation is disabled (regex-only mode is disabled too: deriving from a truncated view would match the full text)',
  docNotJson: 'This body is not JSON; cross-line derivation only supports the JSON preview. Write the regex by hand in the variable row',
  docNoTree: 'This body is not rendered structurally, so it cannot be derived by line. Write the regex by hand in the variable row',
  selectionOutside: 'The selection boundaries are outside the preview body (probably the line-number gutter or outside the box)',
  collapsedNode: 'The selection is not inside the canonical body (probably crossed a collapsed node); expand it first, then box the text',
  regexSynthFailed: 'The selection cannot be turned into a regex',
  boundaryOutsideValue: 'The selection boundaries are not inside this value',
  emptyRange: 'The selection is empty (the start is after the end)',
  deriveFailed: 'Derivation failed (the selection does not match the raw value); no regex was generated. You can box the whole value, or click the value to backfill it as a whole',
  modeDeriveFailed: 'This selection cannot be derived into a regex in “{mode}” mode; you can box the whole value, or click the value to backfill it as a whole',
  modeSwitched: 'Mode switched — test this regex again',

  // ---- Backend limits ----
  valueTooLong: 'The selected value is {len} characters, exceeding the backend capture limit ({max})',
  regexTooLong: 'The derived regex is {len} characters, exceeding the backend limit ({max})',

  // ---- Test gate ----
  noTestChannel: 'This preview has no test channel, so the regex has to be written by hand',
  testOk: 'Test passed',
  testFail: 'Test did not pass',
  testError: 'The test did not run; please retry',
  staleSelection: 'This selection can no longer be derived (the preview underneath probably changed); re-box it or write the regex by hand',
  gateClosed: 'This regex has not been tested yet (or had no hits); click “Test” and make it pass before applying',
  cutSuffix: '… ({n} chars in total)',

  // ---- Hint bar (hintText) ----
  emptyBody: 'The body is empty, so there is nothing to backfill; write the regex by hand in the variable row',
  notJsonBody: 'This response is not JSON, so value backfill is unavailable; write the regex by hand in the variable row',
  xmlBody: 'The body is XML/HTML, which does not support value backfill; write the regex by hand in the variable row',
  noLeaf: 'This response has no pickable value (empty structure or everything collapsed); expand it and click a value, or write the regex by hand in the variable row',
  docTruncated: 'Regex only for this row: the body is truncated, so drag-derivation is disabled',
  docHint: 'Regex only for this row: dragging (across lines and nodes) derives a regex that runs over the whole canonical body; clicking a value still backfills its path',
  clickBackfill: 'Click to backfill: {path}',
  clickBackfillTruncated: ' (the body is truncated, so dragging is disabled)',
  dragOff: 'The body is truncated, so drag-derivation is disabled',
}
