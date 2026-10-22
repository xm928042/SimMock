/**
 * 契约校验（WP9）：按模板断言批量调用 Mock 端点。
 */
import api from './client'

export interface VerifyAssertionResult {
  source: string
  path: string
  op: string
  expected: unknown
  actual: unknown
  passed: boolean
  message: string
}

export interface VerifyItemResult {
  example_id: number | null
  api_id: number | null
  name: string | null
  method: string | null
  path: string | null
  status: number | null
  passed: boolean
  error: string | null
  assertions: VerifyAssertionResult[]
}

export interface VerifyResponse {
  passed: number
  failed: number
  skipped: number
  total: number
  results: VerifyItemResult[]
}

export async function verifyExamples(
  projectId: number,
  exampleIds?: number[],
  baseUrl?: string,
  timeoutS = 10,
): Promise<VerifyResponse> {
  const { data } = await api.post<VerifyResponse>(
    `/projects/${projectId}/verify`,
    { example_ids: exampleIds, base_url: baseUrl, timeout_s: timeoutS },
  )
  return data
}
