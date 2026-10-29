/**
 * System settings draft-validation copy (utils/systemSettingsDraft.ts).
 *
 * The reason comes from the **draft** value, not the stored one: after clearing a
 * field that had a value, "invalid format" would answer the wrong question.
 */
export default {
  ratePositiveInt: '{label} (the count must be a positive integer)',
  describeSkip: '{label} ({reason})',
  empty: 'cannot be empty',
  badFormat: 'invalid format',
}
