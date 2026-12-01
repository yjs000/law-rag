import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type {
  ConversationAccess,
  SubmissionStatus,
} from '../api/conversations.ts'
import { readSubmission } from '../api/conversations.ts'
import type { Terminal } from '../api/events.ts'
import { ApiError } from '../api/http.ts'
import type { QuestionRequest } from '../api/questions.ts'
import { acceptStoredSubmission } from '../api/submission-ledger.ts'
import { useSubmissionLedger } from '../hooks/useSubmissionLedger.ts'
import { FailureNotice } from './FailureNotice.tsx'

export function SubmissionRecovery({
  baseUrl,
  access,
  busy,
  retry,
  restore,
  needsReview,
}: {
  baseUrl: string
  access: ConversationAccess
  busy: boolean
  needsReview: boolean
  retry: (question: QuestionRequest) => Promise<void>
  restore: (
    terminal: Terminal,
    question: QuestionRequest,
    finishedAt: string | null,
  ) => void
}) {
  const client = useQueryClient()
  const ledger = useSubmissionLedger(access, baseUrl)
  const [lookup, setLookup] = useState<{
    key: string
    value: SubmissionStatus
  } | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const [missing, setMissing] = useState<string | null>(null)
  const [checking, setChecking] = useState(false)
  const [retrying, setRetrying] = useState(false)
  const [attempted, setAttempted] = useState<string | null>(null)
  const controller = useRef<AbortController | null>(null)
  const alive = useRef(true)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      controller.current?.abort()
    }
  }, [])
  async function check() {
    const entry = ledger.entry
    if (!entry || controller.current) return
    const pending = new AbortController()
    controller.current = pending
    setChecking(true)
    setError(null)
    setMissing(null)
    try {
      const data = await client.fetchQuery({
        queryKey: [
          'submission-status',
          baseUrl,
          access.ownerId,
          access.conversationId,
          entry.key,
        ],
        queryFn: ({ signal }) =>
          readSubmission(
            baseUrl,
            access,
            entry.key,
            AbortSignal.any([signal, pending.signal]),
          ),
        retry: false,
        staleTime: 0,
      })
      if (!alive.current || pending.signal.aborted) return
      if (!(await acceptStoredSubmission(access, baseUrl, entry.key, data)))
        return
      if (!alive.current || pending.signal.aborted) return
      setLookup({ key: entry.key, value: data })
      if (data.terminal_event)
        restore(data.terminal_event, data.question, data.finished_at)
    } catch (failure) {
      if (!alive.current || pending.signal.aborted) return
      if (failure instanceof ApiError && failure.httpStatus === 404)
        setMissing(entry.key)
      else
        setError(
          failure instanceof ApiError
            ? failure
            : new ApiError('upstream_unavailable'),
        )
    } finally {
      controller.current = null
      if (alive.current) {
        setChecking(false)
        heading.current?.focus()
      }
    }
  }
  const current = lookup?.key === ledger.entry?.key ? lookup?.value : null
  const pending = ledger.entry?.phase === 'pending'
  const previousAttempt = attempted !== null && attempted === ledger.entry?.key
  if (
    (busy && !retrying) ||
    !(
      ledger.error ||
      pending ||
      (needsReview && ledger.entry) ||
      current ||
      previousAttempt ||
      checking
    )
  )
    return null
  const notFound = missing !== null && missing === ledger.entry?.key
  async function retryOriginal() {
    const entry = ledger.entry
    if (!entry?.question || retrying) return
    setAttempted(entry.key)
    setRetrying(true)
    heading.current?.focus()
    try {
      await retry(entry.question)
    } finally {
      if (alive.current) setRetrying(false)
    }
  }
  return (
    <div className="submission-recovery">
      <h3 ref={heading} tabIndex={-1}>
        이전 질문의 처리 확인
      </h3>
      {ledger.error ? (
        <FailureNotice
          error={ledger.error}
          note="기존 대화와 입력은 지우지 않았습니다."
        />
      ) : null}
      {retrying ? (
        <p role="status">
          이전 질문을 다시 보내고 있습니다. 편집 중인 입력은 바꾸지 않습니다.
        </p>
      ) : null}
      {ledger.entry && !busy ? (
        <>
          <p>
            {pending
              ? '전송 결과를 아직 확인하지 못했습니다.'
              : '저장된 이전 질문의 결과를 다시 확인할 수 있습니다.'}{' '}
            상태 확인은 기록만 읽습니다.
          </p>
          <button
            type="button"
            className="button-secondary"
            onClick={() => void check()}
            disabled={checking}
          >
            {checking ? '처리 상태 확인 중…' : '이전 질문 상태 확인'}
          </button>
        </>
      ) : null}
      {current?.state === 'running' && !error ? (
        <p role="status">
          이전 질문이 아직 처리 중입니다. 잠시 후 상태를 다시 확인해 주세요.
        </p>
      ) : null}
      {current && current.state !== 'running' ? (
        <p role="status">저장된 이전 질문의 결과를 확인했습니다.</p>
      ) : null}
      {current ? (
        <details>
          <summary>확인한 이전 질문 보기</summary>
          <p className="preserve-lines">{current.question.question}</p>
        </details>
      ) : null}
      {error ? (
        <FailureNotice error={error} note="입력과 선택은 그대로 유지됩니다." />
      ) : null}
      {previousAttempt && !pending && !retrying ? (
        <p>이전 질문 전송을 시도했습니다. 결과와 기록을 확인해 주세요.</p>
      ) : null}
      {notFound && !busy ? (
        <>
          <p role="status">
            이 요청의 저장 기록을 찾지 못했습니다. 이전 질문을 그대로 다시
            보내면 같은 요청 키를 사용합니다.
          </p>
          {ledger.entry?.question ? (
            <>
              <details>
                <summary>다시 보낼 이전 질문 보기</summary>
                <p className="preserve-lines">
                  {ledger.entry.question.question}
                </p>
              </details>
              <button
                type="button"
                onClick={() => void retryOriginal()}
                disabled={checking}
              >
                이전 질문 그대로 다시 보내기
              </button>
              <p className="muted">지금 편집 중인 입력은 바꾸지 않습니다.</p>
            </>
          ) : (
            <p>
              이전 질문의 입력을 확인할 수 없습니다. 작성 중인 내용을 복사한 뒤
              새 대화를 시작해 주세요.
            </p>
          )}
        </>
      ) : null}
    </div>
  )
}
