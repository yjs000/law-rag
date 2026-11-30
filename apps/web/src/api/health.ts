import { fetchApiJson } from './http.ts'

export async function checkHealth(
  baseUrl: string,
  signal?: AbortSignal,
): Promise<void> {
  const { data: result } = await fetchApiJson(`${baseUrl}/health`, {
    signal,
    timeoutMs: 5_000,
  })
  if (
    typeof result !== 'object' ||
    result === null ||
    !('status' in result) ||
    result.status !== 'ok'
  ) {
    throw new Error('서버 응답을 확인하지 못했습니다.')
  }
}

export async function checkDatabase(
  baseUrl: string,
  signal?: AbortSignal,
): Promise<boolean> {
  const { response, data: result } = await fetchApiJson(`${baseUrl}/ready`, {
    signal,
    timeoutMs: 8_000,
    acceptedStatuses: [503],
  })
  if (
    typeof result !== 'object' ||
    result === null ||
    !('database' in result) ||
    !('status' in result)
  ) {
    throw new Error('서버 응답을 확인하지 못했습니다.')
  }
  if (response.ok && result.status === 'ready' && result.database === 'ok')
    return true
  if (
    response.status === 503 &&
    result.status === 'unavailable' &&
    result.database === 'unavailable'
  )
    return false
  throw new Error('서버 응답을 확인하지 못했습니다.')
}
