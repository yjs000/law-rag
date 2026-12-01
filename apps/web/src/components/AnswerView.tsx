import { useId, useRef, useState } from 'react'
import { SourceDialog } from './SourceDialog.tsx'
import { sourceType, sourceTypeLabels, sourceLocation } from './sourceLabels.ts'
import type { SourceSelection } from '../api/sources.ts'
import type { Answer } from '../api/answers.ts'

const insufficient = {
  not_found:
    '질문에 답할 공식 근거를 충분히 찾지 못했습니다. 설치 목적·지역·시점을 더 구체적으로 알려 주세요.',
  conflicting_sources:
    '확인한 근거가 서로 달라 결론을 내리지 않았습니다. 적용 대상과 시점을 추가로 확인해야 합니다.',
  unsupported_date:
    '요청하신 시점에 적용되는 법률자료를 확인하지 못했습니다. 현재 법률로 바꾸어 답하지 않습니다. 사건이 발생한 날짜를 확인해 주세요.',
} as const

export function AnswerView({
  answer,
  apiBaseUrl,
}: {
  answer: Answer | null
  apiBaseUrl?: string
}) {
  const heading = useId()
  const [selected, setSelected] = useState<SourceSelection | null>(null)
  const trigger = useRef<HTMLButtonElement | null>(null)
  function closeSource() {
    setSelected(null)
    requestAnimationFrame(() => {
      if (trigger.current?.isConnected) trigger.current.focus()
      else document.getElementById(heading)?.focus()
    })
  }
  const title = !answer
    ? '답변'
    : answer.status === 'needs_clarification'
      ? '추가로 알려 주세요'
      : answer.status === 'insufficient_evidence'
        ? '답변을 유보합니다'
        : answer.status === 'out_of_scope'
          ? '지금 안내하기 어려운 질문입니다'
          : '답변'

  return (
    <section aria-labelledby={heading}>
      <h2 id={heading} tabIndex={-1}>
        {title}
      </h2>
      {!answer ? (
        <p>질문을 보낸 뒤 확인 결과가 여기에 표시됩니다.</p>
      ) : (
        <>
          <p className="muted">
            답변 기준일: <time dateTime={answer.as_of}>{answer.as_of}</time>
          </p>
          {answer.status === 'answered' ? (
            <>
              <ul className="answer-claims">
                {answer.claims.map((claim, index) => (
                  <li key={`${answer.request_id}:${index}`}>
                    <p className="preserve-lines">{claim.text}</p>
                    <ul
                      className="citation-links"
                      aria-label={`${index + 1}번째 설명의 출처`}
                    >
                      {[...new Set(claim.evidence_ids)].map((id) => {
                        const number = answer.evidence.findIndex(
                          (item) => item.evidence_id === id,
                        )
                        const evidence = answer.evidence[number]
                        return (
                          <li key={id}>
                            <button
                              type="button"
                              className="citation-button"
                              aria-haspopup="dialog"
                              onClick={(event) => {
                                trigger.current = event.currentTarget
                                setSelected({ evidence, asOf: answer.as_of })
                              }}
                            >
                              출처 {number + 1}:{' '}
                              {sourceTypeLabels[sourceType(evidence)]} ·{' '}
                              {evidence.title} · {sourceLocation(evidence)}
                            </button>
                          </li>
                        )
                      })}
                    </ul>
                  </li>
                ))}
              </ul>
              <p className="muted">
                확인한 공식 자료 범위의 법률정보입니다. 구체적인 상황에 따라
                적용이 달라질 수 있습니다.
              </p>
            </>
          ) : answer.status === 'needs_clarification' ? (
            <>
              <p>
                필요한 사실을 확인한 뒤 안내할 수 있습니다. 아래 내용을 질문에
                덧붙여 주세요.
              </p>
              <ul>
                {answer.questions.map((question, index) => (
                  <li
                    className="preserve-lines"
                    key={`${answer.request_id}:${index}`}
                  >
                    {question}
                  </li>
                ))}
              </ul>
            </>
          ) : answer.status === 'insufficient_evidence' ? (
            <p>{insufficient[answer.reason]}</p>
          ) : (
            <p className="preserve-lines">{answer.explanation}</p>
          )}
        </>
      )}
      {selected ? (
        <SourceDialog
          selection={selected}
          baseUrl={apiBaseUrl}
          onClose={closeSource}
        />
      ) : null}
    </section>
  )
}
