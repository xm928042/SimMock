/**
 * Template editor completion (utils/tplCompletion.ts): namespace descriptions and
 * the variable-source fallback labels.
 *
 * Only `detail`/`documentation` are UI copy; the `v.source === '自动写入'` check in
 * the code compares a backend **data value** and stays untranslated (translating it
 * would make the comparison never match).
 */
export default {
  nsInterfaceDetail: 'Interface-level variables (this API)',
  nsInterfaceDoc:
    'Variables attached to **this API**: the last persisted value plus values captured by this request’s pre/post steps (this request’s value wins). They are not visible from another API. Until a value exists, fall back with `default()`.',
  nsGlobalDetail: 'Project-level variables (stored in the data bank)',
  nsGlobalDoc:
    'Project-level variables stored in the data bank, shared across APIs. Names must match `^[a-zA-Z_][a-zA-Z0-9_]*$`.',

  ifaceVarDetail: 'Interface-level variable (this API: persisted + captured now)',
  globalFromWriteback: 'Global variable (written back by an API)',
  globalPlain: 'Global variable',
}
