import type { StoredMessage } from '../api/conversations.ts'
import { ApiError } from '../api/http.ts'
import { AnswerView } from './AnswerView.tsx'
import { FailureNotice } from './FailureNotice.tsx'

export function ConversationHistory({
  messages,
  baseUrl,
}: {
  messages: readonly StoredMessage[]
  baseUrl: string
}) {
  if (!messages.length)
    return <p className="muted">아직 질문이 없습니다. 첫 질문을 보내보세요.</p>
  return (
    <div className="conversation-history" aria-label="대화 기록">
      {messages.map((message) => {
        if (message.role === 'user')
          return (
            <article key={message.message_id} className="conversation-message">
              <h3>내가 남긴 내용</h3>
              {'question' in message.payload ? (
                <>
                  <p className="preserve-lines">{message.payload.question}</p>
                  {message.payload.region ? (
                    <p className="muted">지역: {message.payload.region}</p>
                  ) : null}
                  {message.payload.purpose ? (
                    <p className="muted">
                      목적:{' '}
                      {message.payload.purpose === 'self_consumption'
                        ? '직접 사용할 전기 생산'
                        : '전기 판매 사업'}
                    </p>
                  ) : null}
                  {message.payload.event_date ? (
                    <p className="muted">
                      사건 날짜: {message.payload.event_date}
                    </p>
                  ) : null}
                  {message.payload.as_of ? (
                    <p className="muted">
                      확인 기준일: {message.payload.as_of}
                    </p>
                  ) : null}
                </>
              ) : (
                <p>
                  설치 조건을{' '}
                  {message.payload.memory_confirmation.action === 'confirm'
                    ? '확인'
                    : message.payload.memory_confirmation.action === 'correct'
                      ? '정정'
                      : '철회'}
                  했습니다.
                </p>
              )}
              {message.execution?.state === 'running' ? (
                <p className="muted">
                  아직 최종 결과가 기록되지 않았습니다. 대화 기록을 새로 확인해
                  주세요.
                </p>
              ) : null}
            </article>
          )
        const event = message.payload
        return (
          <article key={message.message_id} className="conversation-message">
            <h3>확인 결과</h3>
            {event.event === 'completed' ? (
              <AnswerView answer={event.answer} apiBaseUrl={baseUrl} />
            ) : event.event === 'failed' ? (
              <FailureNotice
                error={
                  new ApiError(event.code, { requestId: event.request_id })
                }
                note="입력한 질문은 기록에 남아 있습니다."
              />
            ) : (
              <p>중단한 질문입니다. 입력한 내용은 기록에 남아 있습니다.</p>
            )}
          </article>
        )
      })}
    </div>
  )
}
