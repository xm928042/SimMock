/**
 * Bank operation capture-rule validation (utils/opCaptureRules.ts).
 */
export default {
  guideIface:
    'Use the bare name `{name}` (do not tick “Global” — it is an interface variable, attached to this interface only and never written to the project level)',
  guideGlobal: 'Use the bare name `{name}`; tick the “Global” column to write it to a global variable',
  varsRef:
    'Variable name {raw} is invalid: `vars.{ns}.` is how a template references a variable, not the name itself. {guide}',
  varsRefBare:
    'Variable name {raw} is invalid: `vars.{ns}.` is how a template references a variable, not the name itself. Use a valid bare name (start with a letter; letters, digits and underscores only)',
  ifaceGuide:
    'Use the bare name `{name}` — the prefix is redundant: interface variables do not tick “Global” (they stay on this interface and are not written to the project level); only project-level ones do',
  ifaceGuideBare:
    'Use a bare name (start with a letter; letters, digits and underscores only) — the prefix is redundant: interface variables do not tick “Global”; only project-level ones do',
  ifaceRef:
    'Variable name {raw} is invalid: `{prefix}` is how you reference an interface variable, not the name itself. {guide}',
  bothPrefix: ' (also, `global.` and `interface.` cannot be written together)',
  globalRef:
    'Variable name {raw} is invalid: {prefix} must be followed by a bare name (start with a letter; letters, digits and underscores only)',
  plain: 'Variable name {raw} is invalid: start with a letter; letters, digits and underscores only',
  textNotJson:
    'This body is not JSON, so the path cannot be backfilled automatically; write the JSONPath and regex by hand in the variable row',
}
