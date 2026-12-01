import { useEffect, useId, useRef } from 'react'
import type { KeyboardEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useRetryDelay } from '../hooks/useRetryDelay.ts'
import { FailureNotice } from './FailureNotice.tsx'
import { sourceType, sourceTypeLabels, sourceLocation } from './sourceLabels.ts'
import { ApiError } from '../api/http.ts'
import { lookupSource } from '../api/sources.ts'
import type { SourceSelection } from '../api/sources.ts'

export function SourceDialog({
  selection,
  baseUrl,
  onClose,
}: {
  selection: SourceSelection
  baseUrl: string | undefined
  onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const closeButton = useRef<HTMLButtonElement>(null)
  const heading = useId()
  const query = useQuery({
    queryKey: [
      'source',
      baseUrl,
      selection.evidence.evidence_id,
      selection.asOf,
    ],
    queryFn: ({ signal }) => {
      if (!baseUrl)
        throw new ApiError('upstream_unavailable', { retryable: true })
      return lookupSource(baseUrl, selection, signal)
    },
    enabled: Boolean(baseUrl),
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  useEffect(() => {
    const element = dialog.current
    if (element && !element.open) element.showModal()
    return () => {
      if (element?.open) element.close()
    }
  }, [])
  function cycleFocus(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.key !== 'Tab') return
    const nodes = [
      ...event.currentTarget.querySelectorAll<HTMLElement>(
        'button:not(:disabled), a[href], summary',
      ),
    ].filter((node) => node.getClientRects().length > 0)
    const first = nodes[0]
    const last = nodes.at(-1)
    if (!first || !last) return
    const outside = !event.currentTarget.contains(document.activeElement)
    if (
      outside ||
      (event.shiftKey
        ? document.activeElement === first
        : document.activeElement === last)
    ) {
      event.preventDefault()
      const target = event.shiftKey ? last : first
      target.focus()
    }
  }
  const evidence = selection.evidence
  const kind = sourceType(evidence)
  const normative = kind === 'national_law' || kind === 'administrative_rule'
  const checked = query.data?.item.source_checked_at
  const error = query.error instanceof ApiError ? query.error : null
  const waitSeconds = useRetryDelay(error)

  return (
    <dialog
      ref={dialog}
      className="source-dialog"
      aria-labelledby={heading}
      onKeyDown={cycleFocus}
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
    >
      <div className="source-dialog-header">
        <h2 id={heading}>인용한 원문</h2>
        <button
          ref={closeButton}
          className="button-secondary"
          type="button"
          aria-label="원문 닫기"
          onClick={onClose}
        >
          닫기
        </button>
      </div>
      <h3>
        {evidence.title} · {sourceLocation(evidence)}
      </h3>
      <p className="muted">
        인용한 부분입니다. 전체 내용은 공식 원문에서 확인할 수 있습니다.
      </p>
      <blockquote className="source-quote preserve-lines">
        {evidence.quote}
      </blockquote>
      <dl className="source-info">
        <dt>자료 종류</dt>
        <dd>{sourceTypeLabels[kind]}</dd>
        <dt>답변 기준일</dt>
        <dd>
          <time dateTime={selection.asOf}>{selection.asOf}</time>
        </dd>
        {normative ? (
          <>
            <dt>자료 시행일</dt>
            <dd>
              {evidence.effective_from ? (
                <time dateTime={evidence.effective_from}>
                  {evidence.effective_from}
                </time>
              ) : (
                '확인되지 않음'
              )}
            </dd>
            <dt>자료 적용 종료일</dt>
            <dd>{evidence.effective_until ?? '확인되지 않음'}</dd>
          </>
        ) : (
          <>
            <dt>게시일</dt>
            <dd>
              {evidence.published_on ? (
                <time dateTime={evidence.published_on}>
                  {evidence.published_on}
                </time>
              ) : (
                '확인되지 않음'
              )}
            </dd>
            {kind === 'agency_guidance' ? (
              <>
                <dt>항목 기준일</dt>
                <dd>
                  {evidence.item_reference_day ? (
                    <time dateTime={evidence.item_reference_day}>
                      {evidence.item_reference_day}
                    </time>
                  ) : (
                    '확인되지 않음'
                  )}
                </dd>
              </>
            ) : null}
            <dt>모집 상태</dt>
            <dd>
              {evidence.observed_state === 'closed'
                ? '접수 종료'
                : evidence.observed_state === 'open'
                  ? '자료에 접수 중으로 표시됨'
                  : '확인되지 않음'}
            </dd>
          </>
        )}
      </dl>
      {!normative ? (
        <p className="muted">
          자료에 표시된 날짜 당시의 안내입니다. 현재 신청 자격·접수 가능 여부는
          별도 확인이 필요합니다.
          {kind === 'agency_notice' ? ' 첨부 내용은 확인하지 않았습니다.' : ''}
        </p>
      ) : null}
      <a
        className="source-official-link"
        href={evidence.source_url}
        target="_blank"
        rel="noopener noreferrer"
      >
        공식{' '}
        {kind === 'national_law'
          ? '법령'
          : kind === 'administrative_rule'
            ? '행정규칙'
            : '자료'}{' '}
        원문 보기 (새 탭)
      </a>
      {!baseUrl ? (
        <p role="status">원문 정보 연결을 준비하고 있습니다.</p>
      ) : query.isFetching ? (
        <p role="status">인용과 원문 정보를 확인하고 있습니다.</p>
      ) : query.isError ? (
        <FailureNotice
          error={error}
          waitSeconds={waitSeconds}
          note="답변에 포함된 인용과 공식 링크는 그대로 남아 있습니다."
        />
      ) : query.isSuccess ? (
        <p role="status">보관된 공식 자료의 인용과 버전을 확인했습니다.</p>
      ) : null}
      {checked ? (
        <p className="muted">
          {query.isError || query.isFetching
            ? '이전에 확인한 자료 정보'
            : '자료 확인일'}{' '}
          (한국 시간):{' '}
          <time dateTime={checked}>
            {new Intl.DateTimeFormat('ko-KR', {
              timeZone: 'Asia/Seoul',
              dateStyle: 'medium',
              timeStyle: 'short',
            }).format(new Date(checked))}
          </time>
        </p>
      ) : null}
      {checked && !normative ? (
        <p className="muted">
          확인일은 자료를 조회한 날짜이며 적용일이 아닙니다.
        </p>
      ) : null}
      {query.isError && error?.retryable ? (
        <button
          type="button"
          disabled={query.isFetching || waitSeconds > 0}
          onClick={() => {
            closeButton.current?.focus()
            void query.refetch({ cancelRefetch: false })
          }}
        >
          원문 정보 다시 확인
        </button>
      ) : null}
      {normative ? (
        <details>
          <summary>자료 정보 더보기</summary>
          <dl className="source-info">
            <dt>자료 버전 번호</dt>
            <dd>{evidence.version}</dd>
            <dt>공식 자료 번호</dt>
            <dd>
              {kind === 'administrative_rule'
                ? evidence.source_id.split(':')[1]
                : evidence.source_id}
            </dd>
          </dl>
        </details>
      ) : null}
    </dialog>
  )
}
