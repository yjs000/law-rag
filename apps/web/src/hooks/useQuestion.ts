import { useEffect, useRef, useState } from 'react'
import type { Answer } from '../api/answers.ts'
import type { ConversationAccess } from '../api/conversations.ts'
import {
  submissionKey,
  acknowledgeSubmission,
} from '../api/submission-ledger.ts'
import type { Progress } from '../api/events.ts'
import { ApiError } from '../api/http.ts'
import { streamQuestion } from '../api/question-stream.ts'
import type { QuestionRequest } from '../api/questions.ts'

export type RunState =
  | { status: 'idle' | 'completed' | 'cancelled' }
  | { status: 'running'; phase: 'connecting' | Progress['phase'] }
  | { status: 'failed'; error: ApiError }

export function useQuestion(
  baseUrl: string | undefined,
  conversation?: ConversationAccess,
  onSettled?: () => void,
  onAnswer?: (requestId: string) => void,
) {
  const [run, setRun] = useState<RunState>({ status: 'idle' })
  const [result, setResult] = useState<{
    question: string
    answer: Answer
  } | null>(null)
  const active = useRef<AbortController | null>(null)

  useEffect(
    () => () => {
      const previous = active.current
      active.current = null
      previous?.abort()
    },
    [],
  )

  async function submit(question: QuestionRequest) {
    if (active.current) return
    if (!baseUrl) {
      setRun({ status: 'failed', error: new ApiError('ai_disabled') })
      return
    }
    const controller = new AbortController()
    active.current = controller
    setRun({ status: 'running', phase: 'connecting' })
    let key: string | undefined
    let posted = false
    try {
      if (conversation)
        key = await submissionKey(conversation, baseUrl, question)
      if (active.current !== controller || controller.signal.aborted) return
      posted = true
      const terminal = await streamQuestion(baseUrl, question, {
        signal: controller.signal,
        conversation,
        idempotencyKey: key,
        onProgress(event) {
          if (conversation && key) {
            try {
              acknowledgeSubmission(
                conversation,
                baseUrl,
                key,
                event.request_id,
                false,
              )
            } catch {
              /* Pending key remains safe. */
            }
          }
          if (active.current === controller && !controller.signal.aborted)
            setRun({ status: 'running', phase: event.phase })
        },
      })
      if (active.current !== controller || controller.signal.aborted) return
      if (conversation && key) {
        try {
          acknowledgeSubmission(
            conversation,
            baseUrl,
            key,
            terminal.request_id,
            true,
          )
        } catch {
          /* Replay remains safe after a storage failure. */
        }
      }
      if (terminal.event === 'completed') {
        setResult({ question: question.question, answer: terminal.answer })
        onAnswer?.(terminal.request_id)
        setRun({ status: 'completed' })
      } else if (terminal.event === 'failed') {
        setRun({
          status: 'failed',
          error: new ApiError(terminal.code, {
            retryable: terminal.retryable,
            requestId: terminal.request_id,
            retryAfterSeconds: terminal.retry_after_seconds ?? undefined,
          }),
        })
      } else setRun({ status: 'cancelled' })
    } catch (error) {
      if (conversation && key && error instanceof ApiError && error.requestId) {
        try {
          acknowledgeSubmission(
            conversation,
            baseUrl,
            key,
            error.requestId,
            false,
          )
        } catch {
          /* Preserve pending. */
        }
      }
      if (active.current !== controller) return
      if (controller.signal.aborted) setRun({ status: 'cancelled' })
      else
        setRun({
          status: 'failed',
          error:
            error instanceof ApiError
              ? error
              : new ApiError('internal_error', { retryable: true }),
        })
    } finally {
      if (active.current === controller) active.current = null
      if (posted) onSettled?.()
    }
  }

  function cancel() {
    const previous = active.current
    if (!previous) return
    active.current = null // Invalidate before abort callbacks/late responses can run.
    previous.abort()
    setRun({ status: 'cancelled' })
  }

  return { run, result, submit, cancel }
}
