import { useEffect, useId, useRef, useState } from 'react'
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query'
import type { ConversationAccess } from '../api/conversations.ts'
import {
  changeMemory,
  listMemories,
  readMemorySource,
} from '../api/memories.ts'
import type { Memory, MemoryAction } from '../api/memories.ts'
import { ApiError } from '../api/http.ts'
import { FailureNotice } from './FailureNotice.tsx'
const labels: Record<string, string> = {
  purpose: '설치 목적',
  region: '지역',
  capacity: '용량',
  event_date: '사건 날짜',
  site: '설치 장소',
  stage: '진행 상황',
  ownership: '소유·사용 관계',
  contract: '계약 조건',
}
function MemoryItem({
  baseUrl,
  access,
  memory: listed,
  refresh,
  removed,
}: {
  baseUrl: string
  access: ConversationAccess
  memory: Memory
  refresh: () => void
  removed: () => void
}) {
  const [reviewed, setReviewed] = useState(listed)
  const [draft, setDraft] = useState(listed.value)
  // A successful write is authoritative even if its follow-up GET fails or arrives late.
  const memory = reviewed.version > listed.version ? reviewed : listed
  const [open, setOpen] = useState(false)
  const inputId = useId()
  const originalHeading = useRef<HTMLHeadingElement>(null)
  const sourceButton = useRef<HTMLButtonElement>(null)
  const source = useQuery({
    queryKey: [
      'memory-source',
      baseUrl,
      access.ownerId,
      access.conversationId,
      memory.memory_id,
      memory.version,
    ],
    queryFn: ({ signal }) => readMemorySource(baseUrl, access, memory, signal),
    enabled: open && memory.status !== 'retracted',
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  useEffect(() => {
    if (open) originalHeading.current?.focus()
  }, [open])
  const change = useMutation({
    mutationFn: (action: MemoryAction) =>
      changeMemory(baseUrl, access, reviewed, action, draft),
    retry: false,
    onSuccess: (value) => {
      setReviewed(value)
      refresh()
      if (value.status === 'retracted') removed()
    },
    onError: () => refresh(),
  })
  const stale = memory.version > reviewed.version
  const valid =
    draft.trim().length > 0 && Array.from(draft.trim()).length <= 2000
  const pending = change.isPending
  if (memory.status === 'retracted')
    return (
      <article className="memory-item">
        <p role="status">이 조건을 확인 사실에서 제외했습니다.</p>
      </article>
    )
  return (
    <article className="memory-item">
      <h4>{labels[memory.fact_key] ?? '추가 조건'}</h4>
      <p className="preserve-lines">
        {memory.fact_key === 'purpose'
          ? memory.value === 'self_consumption'
            ? '직접 사용할 전기 생산'
            : memory.value === 'generation_business'
              ? '전기 판매 사업'
              : memory.value
          : memory.value}
      </p>
      <p>
        {memory.status === 'confirmed'
          ? '내가 확인한 사실'
          : memory.kind === 'model_inference'
            ? '모델이 추정한 내용 · 아직 확인하지 않음'
            : '아직 확인하지 않은 내용'}
      </p>
      <p className="muted">
        이 내용은 대화의 설치 조건이며 법률 근거를 대신하지 않습니다.
      </p>
      <button
        ref={sourceButton}
        type="button"
        className="button-secondary"
        onClick={() => setOpen(true)}
        aria-expanded={open}
      >
        원래 발언 보기
      </button>
      {open ? (
        <section aria-label="기억의 원래 발언" className="memory-original">
          <h5 tabIndex={-1} ref={originalHeading}>
            {memory.source.role === 'user'
              ? '내가 남긴 원래 발언'
              : '모델이 남긴 원래 답변'}
          </h5>
          <blockquote className="preserve-lines">
            {memory.source.quote}
          </blockquote>
          {source.isPending ? (
            <p role="status">원래 발언을 확인하고 있습니다.</p>
          ) : null}
          {source.data ? <p className="preserve-lines">{source.data}</p> : null}
          {source.isError ? (
            <>
              <FailureNotice
                error={source.error instanceof ApiError ? source.error : null}
                note="인용한 부분과 수정 입력은 그대로 유지됩니다."
              />
              <button
                type="button"
                onClick={() => void source.refetch()}
                disabled={source.isFetching}
              >
                원래 발언 다시 확인
              </button>
            </>
          ) : null}
          <button
            type="button"
            className="button-secondary"
            onClick={() => {
              setOpen(false)
              sourceButton.current?.focus()
            }}
          >
            발언 닫기
          </button>
        </section>
      ) : null}
      <form
        onSubmit={(event) => {
          event.preventDefault()
          if (!pending && !stale && valid) change.mutate('correct')
        }}
      >
        <label htmlFor={inputId}>정정할 내용</label>
        {memory.fact_key === 'purpose' ? (
          <select
            id={inputId}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          >
            {!['self_consumption', 'generation_business'].includes(draft) ? (
              <option value={draft}>기존 내용 · 다시 확인 필요</option>
            ) : null}
            <option value="self_consumption">직접 사용할 전기 생산</option>
            <option value="generation_business">전기 판매 사업</option>
          </select>
        ) : (
          <textarea
            id={inputId}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            aria-invalid={!valid}
            rows={2}
          />
        )}
        {!valid ? (
          <p role="alert">
            내용을 1~2000자로 적어 주세요. 입력한 내용은 줄이지 않았습니다.
          </p>
        ) : null}
        {stale ? (
          <>
            <p role="alert">
              다른 창에서 내용이 바뀌었습니다. 최신 내용을 검토한 뒤 다시 선택해
              주세요. 수정 중인 입력은 유지됩니다.
            </p>
            <button
              type="button"
              onClick={() => {
                setReviewed(memory)
                change.reset()
              }}
            >
              최신 내용 검토 완료
            </button>
          </>
        ) : null}
        {change.isError ? (
          <FailureNotice
            error={change.error instanceof ApiError ? change.error : null}
            note="수정 중인 입력은 그대로 유지됩니다. 자동으로 다시 저장하지 않습니다."
          />
        ) : null}
        {change.isSuccess ? (
          <p role="status">변경 내용을 저장했습니다.</p>
        ) : null}
        <div className="memory-actions">
          <button type="submit" disabled={pending || stale || !valid}>
            정정 내용 확인·저장
          </button>
          {memory.status !== 'confirmed' ? (
            <button
              type="button"
              className="button-secondary"
              disabled={pending || stale || draft !== reviewed.value}
              onClick={() => change.mutate('confirm')}
            >
              이 내용이 맞아요
            </button>
          ) : null}
          <button
            type="button"
            className="button-secondary"
            disabled={pending || stale}
            onClick={() => {
              if (
                window.confirm(
                  '이 조건을 이후 질문의 확인 사실에서 제외할까요? 원래 발언과 변경 이력은 남습니다.',
                )
              )
                change.mutate('retract')
            }}
          >
            이 조건 제외
          </button>
        </div>
        {pending ? <p role="status">확인 내용을 저장하고 있습니다.</p> : null}
      </form>
    </article>
  )
}
export function MemoryPanel({
  baseUrl,
  access,
}: {
  baseUrl: string
  access: ConversationAccess
}) {
  const client = useQueryClient()
  const [open, setOpen] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const queryKey = ['memories', baseUrl, access.ownerId, access.conversationId]
  const list = useInfiniteQuery({
    queryKey,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listMemories(baseUrl, access, pageParam, signal),
    getNextPageParam: (page) => page.next_after_memory_id ?? undefined,
    enabled: open,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const refresh = () => {
    void client.invalidateQueries({ queryKey })
    void client.invalidateQueries({
      queryKey: [
        'conversation',
        baseUrl,
        access.ownerId,
        access.conversationId,
      ],
    })
  }
  return (
    <section className="memory-panel" aria-label="대화의 확인 조건">
      <h3 ref={heading} tabIndex={-1}>
        대화의 확인 조건
      </h3>
      <button
        type="button"
        className="button-secondary"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        {open ? '조건 목록 접기' : '조건 목록 열기'}
      </button>
      <div hidden={!open}>
        {list.isPending ? <p role="status">조건을 불러오고 있습니다.</p> : null}
        {list.isError ? (
          <>
            <FailureNotice
              error={list.error instanceof ApiError ? list.error : null}
              note={
                list.data
                  ? '이전에 불러온 조건입니다. 최신 상태를 확인하지 못했습니다.'
                  : '입력한 질문과 대화 기록은 유지됩니다.'
              }
            />
            <button
              type="button"
              onClick={() => void list.refetch()}
              disabled={list.isFetching}
            >
              조건 다시 불러오기
            </button>
          </>
        ) : null}
        {list.data && list.data.pages.every((p) => !p.items.length) ? (
          <p>
            아직 정리된 조건이 없습니다. 이전 발언이나 모델의 추정을 자동으로
            확인 사실로 바꾸지 않습니다.
          </p>
        ) : null}
        {list.data?.pages
          .flatMap((p) => p.items)
          .map((memory) => (
            <MemoryItem
              key={memory.memory_id}
              baseUrl={baseUrl}
              access={access}
              memory={memory}
              refresh={refresh}
              removed={() => heading.current?.focus()}
            />
          ))}
        {list.hasNextPage ? (
          <button
            type="button"
            onClick={() => void list.fetchNextPage()}
            disabled={list.isFetching}
          >
            조건 더 보기
          </button>
        ) : null}
        <button
          type="button"
          className="button-secondary"
          onClick={() => void list.refetch()}
          disabled={list.isFetching}
        >
          조건 새로 확인
        </button>
      </div>
    </section>
  )
}
