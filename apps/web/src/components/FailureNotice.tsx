import type { ApiError } from '../api/http.ts'

export function FailureNotice({
  error,
  note,
  waitSeconds = 0,
}: {
  error: ApiError | null
  note?: string
  waitSeconds?: number
}) {
  return (
    <div className="failure-notice">
      <p className="field-error" role="alert">
        {error?.message ?? '처리하지 못했습니다. 잠시 후 다시 시도해 주세요.'}
        {note ? ` ${note}` : ''}
      </p>
      {error?.retryAfterSeconds ? (
        waitSeconds > 0 ? (
          <p className="muted" role="timer" aria-live="off">
            재시도 대기:{' '}
            {waitSeconds > 60
              ? `약 ${Math.ceil(waitSeconds / 60)}분`
              : `${waitSeconds}초`}
          </p>
        ) : (
          <p className="muted" role="status">
            대기 시간이 끝났습니다. 필요하면 다시 요청해 주세요.
          </p>
        )
      ) : null}
    </div>
  )
}
