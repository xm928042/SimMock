/**
 * Errors and diagnostics: frontend fallback copy.
 */
export default {
  network: {
    timeout: 'The request timed out — the service did not respond. Try again later.',
    unreachable: 'Cannot reach the server — check that the backend service is running.',
  },
  request: {
    failed: 'Request failed — please try again later.',
  },
  /** Backend 422 (pydantic) details → human copy (utils/errorText.ts). */
  detail: {
    withField: '{head}: {field}',
    withBound: '{body} ({tail})',
    itemSep: '; ',
    moreItems: ' ({n} items)',

    outOfRange: 'Value is outside the allowed range',
    le: 'Value must not be greater than',
    ge: 'Value must not be less than',
    gt: 'Value must be greater than',
    lt: 'Value must be less than',
    missing: 'Required parameter is missing',
    number: 'Value must be a number',
    integer: 'Value must be an integer',
    text: 'Value must be text',
    boolean: 'Value must be “true” or “false”',
    pattern: 'Value has the wrong format',
    uuid: 'Value is not a valid ID',
    url: 'Value is not a valid URL',
    urlScheme: 'This URL scheme is not allowed',
    json: 'The request body is not valid JSON',
    datetime: 'Value is not a valid datetime',
    date: 'Value is not a valid date',
    tooShort: 'Value is too short',
    tooLong: 'Value is too long',
    atLeast: 'Value must be at least',
    atMost: 'Value must be at most',
    chars: '{n} characters',
    enumValue: 'Value is not one of the allowed options',
    extra: 'Unsupported parameter',
    extraBare: 'The request has extra parameters',
    invalid: 'Invalid parameter',
    invalidAll: 'The request parameters are invalid',
  },
}
