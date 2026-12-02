import { useId, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError } from '../api/http.ts'
import { validateQuestion } from '../api/questions.ts'
import type {
  QuestionErrors,
  QuestionFields,
  QuestionRequest,
} from '../api/questions.ts'
import { useRetryDelay } from '../hooks/useRetryDelay.ts'
import { FailureNotice } from './FailureNotice.tsx'

const empty: QuestionFields = {
  question: '',
  as_of: '',
  event_date: '',
  purpose: '',
  region: '',
}

export function QuestionForm({
  onSubmit,
  cooldownSeconds = 0,
  value,
  onChange,
  running = false,
  unavailableNote,
}: {
  unavailableNote?: string
  running?: boolean
  cooldownSeconds?: number
  value?: QuestionFields
  onChange?: (fields: QuestionFields) => void
  onSubmit?: (request: QuestionRequest) => Promise<void>
}) {
  const id = useId()
  const [localFields, setFields] = useState<QuestionFields>(empty)
  const fields = value ?? localFields
  const [attempted, setAttempted] = useState(false)
  const [busy, setBusy] = useState(false)
  const [details, setDetails] = useState(false)
  const [failure, setFailure] = useState<ApiError | null>(null)
  const submitting = useRef(false)
  const blocked = busy || running
  const localWait = useRetryDelay(failure)
  const waitSeconds = Math.max(localWait, cooldownSeconds)
  const checked: { errors: QuestionErrors } = attempted
    ? validateQuestion(fields)
    : { errors: {} }

  function change(field: keyof QuestionFields, value: string) {
    if (onChange) onChange({ ...fields, [field]: value })
    else setFields((previous) => ({ ...previous, [field]: value }))
    setFailure((previous) =>
      previous?.retryNotBeforeMs && previous.retryNotBeforeMs > Date.now()
        ? previous
        : null,
    )
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (submitting.current || running || !onSubmit || waitSeconds > 0) return
    setAttempted(true)
    const result = validateQuestion(fields)
    if (!result.request) {
      const first = (
        ['question', 'purpose', 'region', 'as_of', 'event_date'] as const
      ).find((field) => result.errors[field])
      if (first !== 'question') setDetails(true)
      if (first)
        requestAnimationFrame(() =>
          document.getElementById(`${id}-${first}`)?.focus(),
        )
      return
    }
    submitting.current = true
    setBusy(true)
    setFailure(null)
    try {
      await onSubmit(result.request)
    } catch (error) {
      setFailure(
        error instanceof ApiError
          ? error
          : new ApiError('internal_error', { retryable: true }),
      )
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }

  return (
    <section className="question-form" aria-labelledby={`${id}-heading`}>
      <h2 id={`${id}-heading`}>태양광 법률 질문</h2>
      <form
        noValidate
        onSubmit={(event) => void submit(event)}
        aria-busy={blocked}
      >
        <label htmlFor={`${id}-question`}>
          궁금한 점 <span className="muted">(필수)</span>
        </label>
        <p id={`${id}-help`} className="muted">
          이름·연락처·상세 주소는 적지 마세요. 설치 목적·지역·진행 상황을 알려
          주시면 도움이 됩니다.
        </p>
        <textarea
          id={`${id}-question`}
          name="question"
          rows={5}
          value={fields.question}
          readOnly={blocked}
          aria-required="true"
          aria-invalid={Boolean(checked.errors.question)}
          aria-describedby={`${id}-help ${id}-count${checked.errors.question ? ` ${id}-question-error` : ''}`}
          onChange={(event) => change('question', event.target.value)}
        />
        <p className="muted" id={`${id}-count`}>
          {[...fields.question].length} / 4000자
        </p>
        {checked.errors.question ? (
          <p id={`${id}-question-error`} className="field-error" role="alert">
            {checked.errors.question}
          </p>
        ) : null}
        <p className="muted">
          날짜를 따로 적지 않으면 질문을 보내는 날(한국 시간)을 기준으로
          확인합니다. 과거 사건은 발생 시점을 추가로 확인합니다.
        </p>
        <details
          open={details}
          onToggle={(event) => setDetails(event.currentTarget.open)}
        >
          <summary>
            설치 정보·날짜 추가 <span className="muted">(선택)</span>
          </summary>
          <div className="form-grid">
            <div>
              <label htmlFor={`${id}-purpose`}>설치 목적</label>
              <select
                id={`${id}-purpose`}
                name="purpose"
                value={fields.purpose}
                disabled={blocked}
                onChange={(event) => change('purpose', event.target.value)}
              >
                <option value="">선택하지 않음</option>
                <option value="self_consumption">직접 사용할 전기 생산</option>
                <option value="generation_business">전기 판매 사업</option>
              </select>
            </div>
            <div>
              <label htmlFor={`${id}-region`}>지역 (시·군·구)</label>
              <input
                id={`${id}-region`}
                name="region"
                value={fields.region}
                readOnly={blocked}
                aria-invalid={Boolean(checked.errors.region)}
                aria-describedby={
                  checked.errors.region ? `${id}-region-error` : undefined
                }
                onChange={(event) => change('region', event.target.value)}
              />
              {checked.errors.region ? (
                <p
                  id={`${id}-region-error`}
                  className="field-error"
                  role="alert"
                >
                  {checked.errors.region}
                </p>
              ) : null}
            </div>
            {(['as_of', 'event_date'] as const).map((field) => (
              <div key={field}>
                <label htmlFor={`${id}-${field}`}>
                  {field === 'as_of'
                    ? '법률을 확인할 기준일'
                    : '사건이 발생한 날짜'}
                </label>
                <input
                  id={`${id}-${field}`}
                  name={field}
                  type="text"
                  placeholder="YYYY-MM-DD"
                  value={fields[field]}
                  readOnly={blocked}
                  aria-invalid={Boolean(checked.errors[field])}
                  aria-describedby={
                    checked.errors[field] ? `${id}-${field}-error` : undefined
                  }
                  onChange={(event) => change(field, event.target.value)}
                />
                {checked.errors[field] ? (
                  <p
                    id={`${id}-${field}-error`}
                    className="field-error"
                    role="alert"
                  >
                    {checked.errors[field]}
                  </p>
                ) : null}
              </div>
            ))}
          </div>
        </details>
        {!onSubmit ? (
          <p className="muted">
            {unavailableNote ??
              '답변 기능을 준비하고 있습니다. 입력한 내용은 유지됩니다.'}
          </p>
        ) : null}
        {failure ? (
          <FailureNotice
            error={failure}
            waitSeconds={localWait}
            note="입력한 내용은 그대로 남아 있습니다."
          />
        ) : null}
        <button
          type="submit"
          disabled={blocked || !onSubmit || waitSeconds > 0}
        >
          {blocked
            ? '확인 중…'
            : waitSeconds > 0
              ? '잠시 후 다시 시도'
              : '질문 보내기'}
        </button>
      </form>
    </section>
  )
}
