/** Transport failures contain fixed public metadata, never upstream response bodies. */
export type ApiErrorCode =
  | 'browser_storage'
  | 'invalid_request'
  | 'not_found'
  | 'http_error'
  | 'request_in_progress'
  | 'state_conflict'
  | 'internal_error'
  | 'ai_disabled'
  | 'corpus_not_ready'
  | 'upstream_unavailable'
  | 'timeout'
  | 'rate_limited'
  | 'budget_exceeded'
  | 'invalid_response'
  | 'provider_access_denied'

const messages: Record<ApiErrorCode, string> = {
  browser_storage:
    '브라우저에 대화 정보를 저장하지 못했습니다. 입력은 그대로 남아 있습니다.',
  invalid_request: '입력 내용을 확인해 주세요.',
  not_found: '요청한 자료를 찾을 수 없습니다.',
  http_error: '요청을 처리할 수 없습니다.',
  request_in_progress:
    '이 질문을 처리하고 있습니다. 대화에서 진행 상태를 확인해 주세요.',
  state_conflict:
    '자료가 변경되었습니다. 최신 내용을 확인한 뒤 다시 시도해 주세요.',
  internal_error: '처리하지 못했습니다. 잠시 후 다시 시도해 주세요.',
  ai_disabled: '현재 답변 기능을 사용할 수 없습니다.',
  corpus_not_ready: '법률자료가 아직 준비되지 않았습니다.',
  upstream_unavailable: '연결에 문제가 있습니다. 잠시 후 다시 시도해 주세요.',
  timeout: '처리 시간이 초과됐습니다. 다시 시도해 주세요.',
  rate_limited: '요청이 많습니다. 잠시 후 다시 시도해 주세요.',
  budget_exceeded:
    '처리 한도를 초과했습니다. 질문을 나누어 다시 시도해 주세요.',
  invalid_response: '서버 응답을 확인하지 못했습니다.',
  provider_access_denied: '답변 기능의 이용 설정을 확인해야 합니다.',
}

export class ApiError extends Error {
  readonly httpStatus: number | undefined
  readonly code: ApiErrorCode
  readonly retryable: boolean
  readonly requestId: string | undefined
  readonly retryAfterSeconds: number | undefined
  readonly retryNotBeforeMs: number | undefined
  readonly receivedAtMs: number

  constructor(
    code: ApiErrorCode,
    options: {
      httpStatus?: number
      retryable?: boolean
      requestId?: string
      retryAfterSeconds?: number
    } = {},
  ) {
    super(messages[code])
    this.name = 'ApiError'
    this.httpStatus = options.httpStatus
    this.code = code
    this.retryable = options.retryable ?? false
    this.requestId = options.requestId
    this.receivedAtMs = Date.now()
    this.retryAfterSeconds = positiveSeconds(options.retryAfterSeconds)
    this.retryNotBeforeMs = this.retryAfterSeconds
      ? this.receivedAtMs + this.retryAfterSeconds * 1000
      : undefined
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function errorCode(value: unknown): value is ApiErrorCode {
  return typeof value === 'string' && Object.hasOwn(messages, value)
}

function requestId(value: unknown): string | undefined {
  return typeof value === 'string' &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
      value,
    )
    ? value
    : undefined
}

function positiveSeconds(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
    ? value
    : undefined
}

export function apiFailure(response: Response, data: unknown): ApiError {
  const header = response.headers.get('Retry-After')
  const retryAfter =
    header && /^[0-9]+$/.test(header)
      ? positiveSeconds(Number(header))
      : undefined
  if (
    record(data) &&
    errorCode(data.code) &&
    typeof data.retryable === 'boolean' &&
    requestId(data.request_id) &&
    (typeof data.message === 'string' ||
      (data.event === 'failed' &&
        Number.isSafeInteger(data.sequence) &&
        Number(data.sequence) > 0))
  ) {
    return new ApiError(data.code, {
      httpStatus: response.status,
      retryable: data.retryable,
      requestId: requestId(data.request_id),
      retryAfterSeconds:
        data.code === 'rate_limited'
          ? (positiveSeconds(data.retry_after_seconds) ?? retryAfter)
          : undefined,
    })
  }
  // A platform 413/429 can have a fixed text/HTML body rather than our JSON contract.
  const code =
    response.status === 413
      ? 'invalid_request'
      : response.status === 429
        ? 'rate_limited'
        : 'invalid_response'
  return new ApiError(code, {
    httpStatus: response.status,
    retryable: response.status !== 413,
    requestId: requestId(response.headers.get('X-Request-ID')),
    retryAfterSeconds: code === 'rate_limited' ? retryAfter : undefined,
  })
}

export async function fetchApiJson(
  url: string,
  options: {
    signal?: AbortSignal
    timeoutMs: number
    acceptedStatuses?: readonly number[]
    method?: 'GET' | 'POST'
    headers?: HeadersInit
    body?: string
  },
): Promise<{ response: Response; data: unknown }> {
  const signal = AbortSignal.any([
    AbortSignal.timeout(options.timeoutMs),
    ...(options.signal ? [options.signal] : []),
  ])
  let response: Response
  try {
    response = await fetch(url, {
      method: options.method,
      headers: options.headers,
      body: options.body,
      signal,
      credentials: 'omit',
      cache: 'no-store',
      redirect: 'error',
    })
  } catch {
    if (options.signal?.aborted) options.signal.throwIfAborted()
    throw new ApiError(signal.aborted ? 'timeout' : 'upstream_unavailable', {
      retryable: true,
    })
  }
  let data: unknown
  try {
    data = await response.json()
  } catch {
    if (options.signal?.aborted) options.signal.throwIfAborted()
    if (!response.ok) throw apiFailure(response, undefined)
    throw new ApiError(signal.aborted ? 'timeout' : 'invalid_response', {
      retryable: true,
    })
  }
  if (!response.ok && !options.acceptedStatuses?.includes(response.status)) {
    throw apiFailure(response, data)
  }
  return { response, data }
}
