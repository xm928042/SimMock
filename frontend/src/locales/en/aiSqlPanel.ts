/**
 * Bank operation backfill notices (utils/bankOpFormApply.ts::captureMergeNote).
 *
 * Only the six keys still referenced via `tr('aiSqlPanel.*')` remain; the rest of
 * the legacy AI SQL panel copy was deleted with the panel.
 * `itemSep` / `nameSep` are join punctuation, not copy: English uses `; ` and `, `
 * with a trailing space (vue-i18n v11 legacy:false does not trim message edges).
 */
export default {
  capturedAdded: 'Filled in {n} variable(s)',
  conflictNames: 'Same name, not overwritten: {list}',
  invalidNames: 'Invalid names skipped: {list}',
  malformedSkipped: '{n} malformed suggestion(s) skipped',
  itemSep: '; ',
  nameSep: ', ',
}
