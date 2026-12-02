/**
 * Paste import (utils/importRequest.ts): format labels and every warning / error.
 */
export default {
  format: {
    curl: 'cURL',
    wget: 'wget',
    powershell: 'PowerShell',
    fetch: 'fetch',
    http: 'HTTP message',
    url: 'URL',
    json: 'JSON (body only)',
    unknown: 'Not recognized',
  },
  warnHostDropped:
    'The target host was dropped and only the path kept (Try always hits the mock endpoint)',
  warnQueryDecode: 'Could not decode query parameter {k}; the raw text was kept',
  warnHeaderSkipped: 'A header could not be parsed and was skipped: {v}',
  warnDataFile: 'data points at a local file ({\'@\'}...), which was ignored — fill in the body by hand',
  warnUnknownOption: 'Unknown option ignored: {v}',
  warnExtraArg: 'Extra argument ignored: {v}',
  errNoUrl: 'No URL found — check that the command is complete',
  warnPostFile: '--post-file points at a local file, which was ignored — fill in the body by hand',
  warnBodyFile: '--body-file points at a local file, which was ignored — fill in the body by hand',
  errNoUri: 'No -Uri found — check that the command is complete',
  warnHeadersNotHash: '-Headers is not a hashtable literal and was ignored',
  errNoFetchUrl: 'No fetch URL found — check that the snippet is complete',
  warnHeadersEmpty: 'The headers object parsed to nothing and was ignored',
  warnStringifyArg: 'The JSON.stringify argument for body could not be parsed and was ignored',
  warnBodyKept: '{method} normally has no body; it was kept — clear it by hand if unwanted',
  errBadRequestLine: 'The first line is not a valid request line — check the format',
  hintUrlOnly:
    'A bare URL only fills in path and query; method / headers / body stay unchanged',
  hintJsonOnly: 'Bare JSON only fills in the body; the other fields stay unchanged',
  errUnrecognized:
    'Content not recognized — paste curl / wget / PowerShell / fetch / an HTTP message / a URL / JSON',
  needContent: 'Paste something first',
}
