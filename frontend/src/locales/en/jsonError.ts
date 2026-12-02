/**
 * Browser JSON.parse errors (utils/jsonErrorText.ts).
 *
 * `}` must be escaped as `{'}'}`: vue-i18n parses bare braces as placeholders.
 */
export default {
  title: 'Invalid JSON',
  location: 'line {line}, column {column}',
  inline: '{location}, {detail}',
  propertyNameUnquoted: 'property names must be wrapped in double quotes',
  propertyNameOrBrace: "expected a property name (in double quotes) or a closing brace {'}'}",
  trailingComma: 'there is a trailing comma before the closing bracket',
  unexpectedToken: 'unexpected character “{token}”',
  unexpectedEnd: 'the JSON ends unexpectedly',
  expectedCommaOrClose: "expected a comma or closing brace {'}'} after the property value",
  expectedCommaOrArrayClose: 'expected a comma or closing bracket ] after the array element',
  expectedColon: 'expected a colon : after the property name',
  expectedValue: 'expected a JSON value (string, number, object, array, true/false/null)',
  trailingContent: 'unexpected content after the JSON ends',
  unknown: 'check that quotes, brackets and commas are balanced',
}
