import { publicEnv } from '../config/public-env'
import { useQuestion } from '../hooks/useQuestion'
import type { RunState } from '../hooks/useQuestion'
import { AnswerView } from './AnswerView'
import { QuestionForm } from './QuestionForm'

const progress = {
  connecting: '질문을 보내고 있습니다.',
  accepted: '질문을 확인하고 있습니다.',
  retrieving: '법률자료를 찾고 있습니다.',
  generating: '답변을 정리하고 있습니다.',
  validating: '근거와 적용 날짜를 확인하고 있습니다.',
} as const

function RunStatus({ run, cancel }: { run: RunState; cancel: () => void }) {
  if (run.status === 'idle') return null
  if (run.status === 'failed')
    return (
      <p role="alert" className="field-error">
        {run.error.message}
        {run.error.retryAfterSeconds
          ? ` ${run.error.retryAfterSeconds}초 후 다시 시도해 주세요.`
          : ''}
      </p>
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

export function QuestionPage() {
  const { run, result, submit, cancel } = useQuestion(publicEnv.apiBaseUrl)
  return (
    <>
      <QuestionForm onSubmit={publicEnv.apiBaseUrl ? submit : undefined} />
      <RunStatus run={run} cancel={cancel} />
      {result ? (
        <p className="answered-question preserve-lines">
          답변한 질문: {result.question}
        </p>
      ) : null}
      <AnswerView
        answer={result?.answer ?? null}
        apiBaseUrl={publicEnv.apiBaseUrl}
      />
    </>
  )
}
