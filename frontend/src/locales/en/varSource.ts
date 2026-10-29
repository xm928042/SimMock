/**
 * Variable source — display copy for the backend's controlled enum.
 *
 * ⚠️ The values here must NOT be compared against data: judgement always uses
 * the backend's Chinese raw values (see `src/utils/varSource.ts`). Changing
 * these to match the data would silently break sorting and write-back labels.
 */
export default {
  manual: 'Manual',
  auto: 'Written back by API',
}
