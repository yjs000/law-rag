import { useImperativeHandle } from 'react'
import type { Ref } from 'react'
import type { ConversationAccess } from '../api/conversations.ts'
import type { QuestionFields } from '../api/questions.ts'
import { publicEnv } from '../config/public-env.ts'
import { useQuestion } from '../hooks/useQuestion.ts'
import type { DisplayedStatus, RunState } from '../hooks/useQuestion.ts'
import { useRetryDelay } from '../hooks/useRetryDelay.ts'
import { FailureNotice } from './FailureNotice.tsx'
import { AnswerView } from './AnswerView.tsx'
import { QuestionForm } from './QuestionForm.tsx'
import { SubmissionRecovery } from './SubmissionRecovery.tsx'

const progress = {
  connecting: '질문을 보내고 있습니다.',
  accepted: '질문을 확인하고 있습니다.',
  retrieving: '법률자료를 찾고 있습니다.',
  generating: '답변을 정리하고 있습니다.',
  validating: '근거와 적용 날짜를 확인하고 있습니다.',
} as const

function RunStatus({
  run,
  cancel,
  waitSeconds,
}: {
  run: RunState
  cancel: () => void
  waitSeconds: number
}) {
  if (run.status === 'idle') return null
  if (run.status === 'failed')
    return (
      <FailureNotice
        error={run.error}
        waitSeconds={waitSeconds}
        note="입력한 질문은 그대로 남아 있습니다."
      />
    )
  return (
    <div className="run-state">
      <p role="status" aria-live="polite">
        {run.status === 'running'
          ? progress[run.phase]
          : run.status === 'cancelled'
            ? '요청을 중단했습니다. 입력한 질문은 그대로 남아 있습니다.'
            : '확인 결과가 도착했습니다.'}
      </p>
      {run.status === 'running' ? (
        <button className="button-secondary" type="button" onClick={cancel}>
          요청 취소
        </button>
      ) : null}
    </div>
  )
}

export function QuestionPage({
  conversation,
  fields,
  onChange,
  onSettled,
  seenRequestIds = [],
  onAnswer,
  onStatus,
  disabled = false,
  ref,
}: {
  conversation?: ConversationAccess
  fields?: QuestionFields
  onChange?: (fields: QuestionFields) => void
  onSettled?: () => void
  onAnswer?: (requestId: string) => void
  onStatus?: (status: DisplayedStatus | null) => void
  seenRequestIds?: readonly string[]
  disabled?: boolean
  ref?: Ref<{ cancel: () => void }>
} = {}) {
  const {
    run,
    result: latest,
    submit,
    cancel,
    persistenceError,
    restore,
  } = useQuestion(publicEnv.apiBaseUrl, {
    conversation,
    onSettled,
    onAnswer,
    onStatus,
  })
  useImperativeHandle(ref, () => ({ cancel }))
  const result = latest
  const waitSeconds = useRetryDelay(run.status === 'failed' ? run.error : null)
  return (
    <>
      <QuestionForm
        onSubmit={publicEnv.apiBaseUrl && !disabled ? submit : undefined}
        value={fields}
        onChange={onChange}
        cooldownSeconds={waitSeconds}
        running={run.status === 'running'}
        unavailableNote={
          conversation
            ? '대화 기록을 확인한 뒤 질문을 보낼 수 있습니다. 입력은 유지됩니다.'
            : undefined
        }
      />
      {persistenceError ? (
        <FailureNotice
          error={persistenceError}
          note="대화 기록을 확인한 뒤 다시 시도해 주세요."
        />
      ) : null}
      <RunStatus run={run} cancel={cancel} waitSeconds={waitSeconds} />
      {conversation && publicEnv.apiBaseUrl ? (
        <SubmissionRecovery
          baseUrl={publicEnv.apiBaseUrl}
          access={conversation}
          busy={run.status === 'running'}
          needsReview={run.status === 'failed' || run.status === 'cancelled'}
          retry={submit}
          restore={restore}
        />
      ) : null}
      {result && !seenRequestIds.includes(result.answer.request_id) ? (
        <p className="answered-question preserve-lines">
          답변한 질문: {result.question}
        </p>
      ) : null}
      {result || !conversation ? (
        <AnswerView
          answer={result?.answer ?? null}
          apiBaseUrl={publicEnv.apiBaseUrl}
        />
      ) : null}
    </>
  )
}
