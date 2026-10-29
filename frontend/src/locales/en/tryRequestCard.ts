/**
 * Headers textbox parse errors for the try-it request card
 * (utils/tryRequestCard.ts).
 *
 * The example object's braces must be escaped: a bare `{"Content-Type": …}` is parsed
 * as a placeholder and throws "Invalid token in placeholder".
 */
export default {
  invalidJson: 'Headers is not valid JSON: {msg}',
  mustBeObject:
    "Headers must be a JSON object, for example {'{'}\"Content-Type\": \"application/json\"{'}'}",
}
