import { useEffect, useRef, useState } from 'react'
import type { Answer } from '../api/answers.ts'
import type { ConversationAccess } from '../api/conversations.ts'
import type { Progress, Terminal } from '../api/events.ts'
import { ApiError } from '../api/http.ts'
import type { ApiErrorCode } from '../api/http.ts'
import { streamQuestion } from '../api/question-stream.ts'
import type { QuestionRequest } from '../api/questions.ts'
import {
  acknowledgeSubmission,
  submissionKey,
} from '../api/submission-ledger.ts'

export type RunState =
  | { status: 'idle' | 'completed' | 'cancelled' }
  | { status: 'running'; phase: 'connecting' | Progress['phase'] }
  | { status: 'failed'; error: ApiError }
export type DisplayedStatus =
  | { requestId: string; kind: 'failed'; code: ApiErrorCode }
  | { requestId: string; kind: 'cancelled' }
type Options = {
  conversation?: ConversationAccess
  onSettled?: () => void
  onAnswer?: (requestId: string) => void
  onStatus?: (status: DisplayedStatus | null) => void
}

export function useQuestion(
  baseUrl: string | undefined,
  { conversation, onSettled, onAnswer, onStatus }: Options = {},
) {
  const [run, setRun] = useState<RunState>({ status: 'idle' })
  const [result, setResult] = useState<{
    question: string
    answer: Answer
  } | null>(null)
  const [persistenceError, setPersistenceError] = useState<ApiError | null>(
    null,
  )
  const active = useRef<AbortController | null>(null)
  const requestId = useRef<string | null>(null)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      const previous = active.current
      active.current = null
      previous?.abort()
    }
  }, [])

  function present(
    terminal: Terminal,
    question: QuestionRequest,
    finishedAt?: string | null,
  ) {
    requestId.current = terminal.request_id
    if (terminal.event === 'completed') {
      setResult({ question: question.question, answer: terminal.answer })
      setRun({ status: 'completed' })
      onStatus?.(null)
      onAnswer?.(terminal.request_id)
    } else if (terminal.event === 'failed') {
      const delay = terminal.retry_after_seconds
      const remaining =
        delay && finishedAt
          ? Math.min(
              delay,
              Math.max(
                0,
                Math.ceil(
                  (Date.parse(finishedAt) + delay * 1000 - Date.now()) / 1000,
                ),
              ),
            )
          : delay
      setRun({
        status: 'failed',
        error: new ApiError(terminal.code, {
          retryable: terminal.retryable,
          requestId: terminal.request_id,
          retryAfterSeconds: remaining ?? undefined,
        }),
      })
      onStatus?.({
        requestId: terminal.request_id,
        kind: 'failed',
        code: terminal.code,
      })
    } else {
      setRun({ status: 'cancelled' })
      onStatus?.({ requestId: terminal.request_id, kind: 'cancelled' })
    }
  }

  function restore(
    terminal: Terminal,
    question: QuestionRequest,
    finishedAt: string | null,
  ) {
    if (!alive.current || active.current) return
    setPersistenceError(null)
    present(terminal, question, finishedAt)
    onSettled?.()
  }

  async function submit(question: QuestionRequest) {
    if (active.current) return
    if (!baseUrl) {
      setRun({ status: 'failed', error: new ApiError('ai_disabled') })
      return
    }
    const controller = new AbortController()
    active.current = controller
    requestId.current = null
    setRun({ status: 'running', phase: 'connecting' })
    setPersistenceError(null)
    onStatus?.(null)
    let key: string | undefined
    let posted = false
    try {
      if (conversation)
        key = await submissionKey(
          conversation,
          baseUrl,
          question,
          controller.signal,
        )
      if (active.current !== controller || controller.signal.aborted) return
      posted = true
      const terminal = await streamQuestion(baseUrl, question, {
        signal: controller.signal,
        conversation,
        idempotencyKey: key,
        onProgress(event) {
          if (conversation && key)
            void acknowledgeSubmission(
              conversation,
              baseUrl,
              key,
              event.request_id,
              false,
            ).catch(() => {
              if (alive.current && active.current === controller)
                setPersistenceError(new ApiError('browser_storage'))
            })
          if (active.current === controller && !controller.signal.aborted) {
            requestId.current = event.request_id
            setRun({ status: 'running', phase: event.phase })
          }
        },
      })
      if (active.current !== controller || controller.signal.aborted) return
      if (conversation && key) {
        try {
          await acknowledgeSubmission(
            conversation,
            baseUrl,
            key,
            terminal.request_id,
            true,
          )
        } catch {
          if (alive.current && active.current === controller)
            setPersistenceError(new ApiError('browser_storage'))
        }
      }
      if (active.current !== controller || controller.signal.aborted) return
      present(terminal, question)
    } catch (error) {
      if (conversation && key && error instanceof ApiError && error.requestId) {
        try {
          await acknowledgeSubmission(
            conversation,
            baseUrl,
            key,
            error.requestId,
            false,
          )
        } catch {
          if (alive.current && active.current === controller)
            setPersistenceError(new ApiError('browser_storage'))
        }
      }
      if (active.current !== controller) return
      if (controller.signal.aborted) setRun({ status: 'cancelled' })
      else {
        const failure =
          error instanceof ApiError
            ? error
            : new ApiError('internal_error', { retryable: true })
        setRun({ status: 'failed', error: failure })
        if (failure.requestId)
          onStatus?.({
            requestId: failure.requestId,
            kind: 'failed',
            code: failure.code,
          })
      }
    } finally {
      if (active.current === controller) active.current = null
      if (posted) onSettled?.()
    }
  }
  function cancel() {
    const previous = active.current
    if (!previous) return
    active.current = null
    previous.abort()
    setRun({ status: 'cancelled' })
    if (requestId.current)
      onStatus?.({ requestId: requestId.current, kind: 'cancelled' })
  }
  return { run, result, submit, cancel, restore, persistenceError }
}
