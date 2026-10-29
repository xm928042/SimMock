/**
 * Monaco template completion: context variables and directive docs
 * (utils/tplCompletionProvider.ts).
 *
 * The braces in `directiveSwitch` are escaped as `{'{'}` / `{'}'}` — a bare
 * `{ ... }` is parsed as a vue-i18n placeholder and throws on compile.
 */
export default {
  ctxRequest: 'Request object (method/path/headers/query/body/...)',
  ctxPath: 'Path parameters dict',
  ctxFaker: 'faker namespace (faker.name(), ...)',

  propMethod: 'HTTP method',
  propPath: 'Request path (without the query string)',
  propHeaders: 'Request headers dict (keys are case-sensitive)',
  propQuery: 'Query parameters dict',
  propBody: 'Raw body string',
  propClientIp: 'Client IP string',

  directiveIf:
    'Conditional branch: when the expression is true take $then, otherwise $else; without $else the node is removed.',
  directiveThen: 'Node used when $if is true.',
  directiveElse: 'Node used when $if is false. Optional.',
  directiveSet: 'Declares local variables; other keys in the same object can reference these names.',
  directiveSwitch:
    "Multi-branch selection: the value is an **array**; the first branch whose $if is true wins, with an optional {'{'} \"$else\": ... {'}'} at the end as a fallback.",
  directiveRaw: 'Emit as-is, skipping template rendering. Often used to pass a whole JSON document through.',

  directiveHeader: '**{key}** — Mock API Platform directive',
  examplePrefix: 'Example: `',
}
