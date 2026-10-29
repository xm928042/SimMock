/**
 * AI SQL panel pure-logic copy (utils/aiSqlPanel.ts).
 *
 * `itemSep` / `nameSep` are join punctuation, not copy: English uses `; ` and `, `
 * with a trailing space. Verified with a probe that this repo's vue-i18n (v11,
 * legacy:false) does **not** trim message edges, so the space survives.
 */
export default {
  justNow: 'just now',
  minutesAgo: '{n} min ago',
  hoursAgo: '{n} hr ago',
  yesterdayAt: 'Yesterday {time}',
  untitledConv: '(Untitled chat)',

  capturedAdded: 'Filled in {n} variable(s)',
  conflictNames: 'Same name, not overwritten: {list}',
  invalidNames: 'Invalid names skipped: {list}',
  malformedSkipped: '{n} malformed suggestion(s) skipped',
  itemSep: '; ',
  nameSep: ', ',

  discarded: 'This run belongs to another chat; it was discarded. {tail}',
  discardedInHistory: 'that turn is still in history',
  discardedAfterSave: 'save this operation and it will be in history',
}
