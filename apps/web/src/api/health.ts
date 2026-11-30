export async function checkHealth(
  baseUrl: string,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(`${baseUrl}/health`, {
    signal: AbortSignal.any([
      AbortSignal.timeout(5_000),
      ...(signal ? [signal] : []),
    ]),
  })
  if (!response.ok) throw new Error('서버에 연결하지 못했습니다.')
  const result: unknown = await response.json()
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
  const response = await fetch(`${baseUrl}/ready`, {
    signal: AbortSignal.any([
      AbortSignal.timeout(8_000),
      ...(signal ? [signal] : []),
    ]),
  })
  if (!response.ok && response.status !== 503) {
    throw new Error('데이터베이스 연결을 확인하지 못했습니다.')
  }
  const result: unknown = await response.json()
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
