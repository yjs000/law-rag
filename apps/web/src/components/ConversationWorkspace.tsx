import { useEffect, useImperativeHandle, useRef, useState } from 'react'
import type { Ref } from 'react'
import {
  useInfiniteQuery,
  useMutation,
  useQueryClient,
} from '@tanstack/react-query'
import { uuid } from '../api/answers.ts'
import {
  createConversation,
  listConversations,
  readConversation,
} from '../api/conversations.ts'
import type { ConversationAccess } from '../api/conversations.ts'
import {
  EMPTY_QUESTION_FIELDS,
  readDraft,
  writeDraft,
} from '../api/conversation-session.ts'
import { ApiError } from '../api/http.ts'
import type { QuestionFields } from '../api/questions.ts'
import { reconcileSubmission } from '../api/submission-ledger.ts'
import { useAnonymousOwner } from '../hooks/useAnonymousOwner.ts'
import { MemoryPanel } from './MemoryPanel.tsx'
import { ConversationHistory } from './ConversationHistory.tsx'
import { FailureNotice } from './FailureNotice.tsx'
import { QuestionForm } from './QuestionForm.tsx'
import { QuestionPage } from './QuestionPage.tsx'
import type { DisplayedStatus } from '../hooks/useQuestion.ts'

function selectedFromUrl() {
  const values = new URL(location.href).searchParams.getAll('conversation')
  if (!values.length) return null
  return values.length === 1 && uuid.safeParse(values[0]).success
    ? values[0]!.toLowerCase()
    : 'invalid'
}
const dateFormat = new Intl.DateTimeFormat('ko-KR', {
  dateStyle: 'short',
  timeStyle: 'medium',
  timeZone: 'Asia/Seoul',
})
const errorOf = (error: unknown) => (error instanceof ApiError ? error : null)

type DraftHandle = { cancel: () => void; fields: () => QuestionFields }

function DraftQuestion({
  baseUrl,
  access,
  cached,
  remember,
  onSettled,
  seen,
  disabled,
  questionRef,
  onAnswer,
  onStatus,
}: {
  baseUrl: string
  access: ConversationAccess
  cached: { fields: QuestionFields; failed: boolean } | undefined
  remember: (fields: QuestionFields, failed: boolean) => void
  onSettled: () => void
  seen: readonly string[]
  disabled: boolean
  questionRef: Ref<DraftHandle>
  onAnswer: (requestId: string) => void
  onStatus: (status: DisplayedStatus | null) => void
}) {
  const [state, setState] = useState(() => {
    try {
      return {
        fields:
          cached?.fields ??
          readDraft(baseUrl, access.ownerId, access.conversationId),
        error: cached?.failed
          ? new ApiError('browser_storage')
          : (null as ApiError | null),
      }
    } catch {
      return {
        fields: cached?.fields ?? { ...EMPTY_QUESTION_FIELDS },
        error: new ApiError('browser_storage'),
      }
    }
  })
  const transport = useRef<{ cancel: () => void }>(null)
  useImperativeHandle(questionRef, () => ({
    cancel: () => transport.current?.cancel(),
    fields: () => state.fields,
  }))
  function change(fields: QuestionFields) {
    remember(fields, true)
    setState((previous) => ({ ...previous, fields }))
    try {
      writeDraft(baseUrl, access.ownerId, access.conversationId, fields)
      remember(fields, false)
      setState((previous) => ({ ...previous, error: null }))
    } catch {
      setState((previous) => ({
        ...previous,
        error: new ApiError('browser_storage'),
      }))
    }
  }
  return (
    <>
      {state.error ? (
        <>
          <FailureNotice
            error={state.error}
            note="새로고침 전에 질문과 추가 정보를 복사해 두세요."
          />
          <button
            type="button"
            className="button-secondary"
            onClick={() => change(state.fields)}
          >
            입력 보관 다시 시도
          </button>
        </>
      ) : null}
      <QuestionPage
        ref={transport}
        conversation={access}
        fields={state.fields}
        onChange={change}
        onSettled={onSettled}
        seenRequestIds={seen}
        onAnswer={onAnswer}
        onStatus={onStatus}
        disabled={disabled}
      />
    </>
  )
}

export function ConversationWorkspace({ baseUrl }: { baseUrl: string }) {
  const client = useQueryClient()
  const auth = useAnonymousOwner(baseUrl)
  const [selected, setSelected] = useState(selectedFromUrl)
  const [displayedStatus, setDisplayedStatus] = useState<{
    namespace: string
    value: DisplayedStatus
  } | null>(null)
  const [latestAnswer, setLatestAnswer] = useState<{
    namespace: string
    requestId: string
  } | null>(null)
  const [drafts, setDrafts] = useState<
    Record<string, { fields: QuestionFields; failed: boolean }>
  >({})
  const [freshDraft, setFreshDraft] = useState<QuestionFields | null>(null)
  const freshDraftRef = useRef<QuestionFields | null>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const question = useRef<DraftHandle>(null)
  const navigation = useRef(0)
  const createPending = useRef(false)
  const ownerId = auth.owner.data
  const credential = auth.credential
  const usable = Boolean(ownerId && credential && !auth.owner.isError)
  const listKey = ['conversations', baseUrl, ownerId]
  const detailKey = ['conversation', baseUrl, ownerId, selected]
  const listing = useInfiniteQuery({
    queryKey: listKey,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listConversations(baseUrl, credential!, pageParam, signal),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: usable,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const valid = selected !== null && uuid.safeParse(selected).success
  const detail = useInfiniteQuery({
    queryKey: detailKey,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam, signal }) => {
      const data = await readConversation(
        baseUrl,
        credential!,
        selected!,
        pageParam,
        signal,
      )
      let storageError = false
      try {
        await reconcileSubmission(
          {
            ownerId: ownerId!,
            credential: credential!,
            conversationId: selected!,
          },
          baseUrl,
          data.messages.flatMap((message) =>
            message.execution ? [message.execution] : [],
          ),
        )
      } catch {
        storageError = true
      }
      return { ...data, storageError }
    },
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: usable && valid,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  function navigate(id: string) {
    const url = new URL(location.href)
    url.searchParams.set('conversation', id)
    history.pushState(null, '', url)
    setLatestAnswer(null)
    setDisplayedStatus(null)
    setSelected(id)
  }
  function choose(id: string) {
    if (id === selected) {
      heading.current?.focus()
      return
    }
    navigation.current++
    question.current?.cancel()
    navigate(id)
  }
  useEffect(() => {
    function back() {
      navigation.current++
      question.current?.cancel()
      setLatestAnswer(null)
      setDisplayedStatus(null)
      setSelected(selectedFromUrl())
    }
    window.addEventListener('popstate', back)
    return () => window.removeEventListener('popstate', back)
  }, [])
  useEffect(() => {
    if (selected) heading.current?.focus()
  }, [selected])
  const creating = useMutation({
    mutationFn: async ({
      epoch,
      fresh,
    }: {
      epoch: number
      fresh?: boolean
    }) => {
      if (fresh) await auth.resetForNew()
      const owner = await auth.forNewConversation()
      const conversation = await createConversation(baseUrl, owner.credential)
      return { owner, conversation, epoch }
    },
    onSettled: () => {
      createPending.current = false
    },
    onSuccess: ({ owner, conversation, epoch }) => {
      if (auth.token.current !== owner.credential) return
      const copy = freshDraftRef.current
      if (copy) {
        const key = `${owner.ownerId}:${conversation.conversation_id}`
        let failed = false
        try {
          writeDraft(baseUrl, owner.ownerId, conversation.conversation_id, copy)
        } catch {
          failed = true
        }
        setDrafts((previous) => ({
          ...previous,
          [key]: { fields: copy, failed },
        }))
        freshDraftRef.current = null
        setFreshDraft(null)
      }
      void client.invalidateQueries({
        queryKey: ['conversations', baseUrl, owner.ownerId],
      })
      if (
        navigation.current === epoch &&
        auth.token.current === owner.credential
      )
        navigate(conversation.conversation_id)
    },
  })
  const messages = detail.data?.pages.flatMap((page) => page.messages) ?? []
  const access =
    ownerId && credential && valid
      ? { ownerId, credential, conversationId: selected! }
      : null
  const namespace = access ? `${access.ownerId}:${access.conversationId}` : ''
  const seen = messages.flatMap((message) =>
    message.role === 'assistant' ? [message.payload.request_id] : [],
  )
  const storageError = detail.data?.pages.some((page) => page.storageError)
    ? new ApiError('browser_storage')
    : null
  function newConversation() {
    if (createPending.current) return
    createPending.current = true
    navigation.current++
    question.current?.cancel()
    creating.mutate({ epoch: navigation.current })
  }
  const credentialInvalid = [
    auth.owner.error,
    listing.error,
    detail.error,
  ].some((error) => error instanceof ApiError && error.httpStatus === 401)
  function updateFreshDraft(fields: QuestionFields) {
    freshDraftRef.current = fields
    setFreshDraft(fields)
  }
  const showFreshDraft = Boolean(
    freshDraft && (!access || creating.isPending || detail.isError),
  )
  function freshStart() {
    if (createPending.current) return
    if (
      !window.confirm(
        '이전 대화를 열던 브라우저 정보를 지우면 다시 열 수 없습니다. 작성 중인 입력만 새 대화로 옮겨 시작할까요?',
      )
    )
      return
    const copy = question.current?.fields() ?? drafts[namespace]?.fields
    if (copy) updateFreshDraft(copy)
    createPending.current = true
    navigation.current++
    question.current?.cancel()
    creating.mutate({ epoch: navigation.current, fresh: true })
  }
  return (
    <>
      <section aria-labelledby="conversations-heading">
        <h2 id="conversations-heading">이 브라우저의 대화</h2>
        <p className="muted">
          대화는 자동으로 만료되지 않습니다. 브라우저의 대화 정보를 잃으면
          복구하거나 다른 기기로 옮길 수 없습니다.
        </p>
        <button
          type="button"
          onClick={newConversation}
          disabled={creating.isPending || Boolean(auth.storageError)}
        >
          {creating.isPending ? '대화 준비 중…' : '새 대화 시작'}
        </button>
        {auth.storageError || storageError ? (
          <FailureNotice error={auth.storageError ?? storageError} />
        ) : null}
        {auth.storageError ? (
          <button
            type="button"
            className="button-secondary"
            onClick={auth.retryStorage}
          >
            브라우저 정보 다시 확인
          </button>
        ) : null}
        {credentialInvalid || auth.storageError ? (
          <>
            <p role="alert">
              이 브라우저의 대화 정보를 확인할 수 없습니다. 이전 대화의 복구와
              다른 기기 이전은 지원하지 않습니다.
            </p>
            <button
              type="button"
              className="button-secondary"
              onClick={freshStart}
              disabled={creating.isPending}
            >
              새 대화 정보로 다시 시작
            </button>
          </>
        ) : null}
        {creating.isError ? (
          <FailureNotice error={errorOf(creating.error)} />
        ) : null}
        {auth.owner.isFetching ? (
          <p role="status">대화 정보를 확인하고 있습니다.</p>
        ) : null}
        {auth.owner.isError ? (
          <>
            <FailureNotice
              error={errorOf(auth.owner.error)}
              note="브라우저의 대화 정보는 지우지 않았습니다."
            />
            <button
              type="button"
              className="button-secondary"
              onClick={() => void auth.owner.refetch()}
              disabled={auth.owner.isFetching}
            >
              대화 정보 다시 확인
            </button>
          </>
        ) : null}
        {listing.isFetching && !listing.data ? (
          <p role="status">대화 목록을 불러오고 있습니다.</p>
        ) : null}
        {listing.isError ? (
          <>
            <FailureNotice error={errorOf(listing.error)} />
            <button
              type="button"
              className="button-secondary"
              onClick={() => void listing.refetch()}
              disabled={listing.isFetching}
            >
              목록 다시 불러오기
            </button>
          </>
        ) : null}
        {usable && listing.data?.pages[0]?.items.length === 0 ? (
          <p>아직 저장한 대화가 없습니다.</p>
        ) : null}
        {listing.isError && listing.data ? (
          <p role="status">
            이전에 불러온 목록입니다. 최신 상태를 확인하지 못했습니다.
          </p>
        ) : null}
        {listing.data ? (
          <nav aria-label="저장한 대화">
            <ul className="conversation-list">
              {listing.data.pages
                .flatMap((page) => page.items)
                .map((item) => (
                  <li key={item.conversation_id}>
                    <a
                      href={`?conversation=${item.conversation_id}`}
                      aria-current={
                        selected === item.conversation_id ? 'page' : undefined
                      }
                      onClick={(event) => {
                        if (
                          !event.metaKey &&
                          !event.ctrlKey &&
                          !event.shiftKey &&
                          !event.altKey &&
                          event.button === 0
                        ) {
                          event.preventDefault()
                          choose(item.conversation_id)
                        }
                      }}
                    >
                      {dateFormat.format(new Date(item.created_at))} 시작한 대화
                    </a>
                  </li>
                ))}
            </ul>
          </nav>
        ) : null}
        {listing.hasNextPage ? (
          <button
            type="button"
            className="button-secondary"
            onClick={() => void listing.fetchNextPage()}
            disabled={listing.isFetching}
          >
            대화 더 보기
          </button>
        ) : null}
      </section>
      <section
        className="selected-conversation"
        aria-labelledby="selected-conversation-heading"
      >
        <h2 id="selected-conversation-heading" ref={heading} tabIndex={-1}>
          선택한 대화
        </h2>
        {!selected ? (
          <p>새 대화를 시작하거나 목록에서 대화를 선택해 주세요.</p>
        ) : !valid ? (
          <p role="alert">대화 주소를 확인하고 목록에서 다시 선택해 주세요.</p>
        ) : null}
        {selected && valid && !credential ? (
          <p>
            이 대화를 열 브라우저 정보가 없습니다. 자격정보를 잃은 대화는 복구할
            수 없습니다.
          </p>
        ) : null}
        {detail.isFetching && !detail.data && usable && valid ? (
          <p role="status">대화 기록을 불러오고 있습니다.</p>
        ) : null}
        {detail.isError ? (
          <>
            <FailureNotice
              error={errorOf(detail.error)}
              note="선택한 대화와 입력은 유지됩니다."
            />
            <button
              type="button"
              className="button-secondary"
              onClick={() => void detail.refetch()}
              disabled={detail.isFetching}
            >
              기록 다시 불러오기
            </button>
          </>
        ) : null}
        {detail.isError && detail.data ? (
          <p role="status">
            이전에 불러온 기록입니다. 최신 상태를 확인하지 못했습니다.
          </p>
        ) : null}
        {detail.data ? (
          <>
            <ConversationHistory
              messages={messages
                .filter((message) => {
                  const status =
                    displayedStatus?.namespace === namespace
                      ? displayedStatus.value
                      : null
                  if (
                    message.role === 'assistant' &&
                    status?.requestId === message.payload.request_id &&
                    status.kind === message.payload.event &&
                    (status.kind !== 'failed' ||
                      (message.payload.event === 'failed' &&
                        status.code === message.payload.code))
                  )
                    return false
                  return true
                })
                .filter(
                  (message) =>
                    message.role !== 'assistant' ||
                    latestAnswer?.namespace !== namespace ||
                    message.payload.request_id !== latestAnswer.requestId,
                )}
              baseUrl={baseUrl}
            />
            <button
              type="button"
              className="button-secondary"
              onClick={() => void detail.refetch()}
              disabled={detail.isFetching}
            >
              대화 기록 새로 확인
            </button>
            {detail.hasNextPage ? (
              <button
                type="button"
                className="button-secondary"
                onClick={() => void detail.fetchNextPage()}
                disabled={detail.isFetching}
              >
                기록 더 보기
              </button>
            ) : null}
          </>
        ) : null}
        {access && usable && detail.data ? (
          <MemoryPanel
            key={`memory:${namespace}`}
            baseUrl={baseUrl}
            access={access}
          />
        ) : null}
        {access && !showFreshDraft ? (
          <DraftQuestion
            key={namespace}
            baseUrl={baseUrl}
            access={access}
            cached={drafts[namespace]}
            remember={(fields, failed) =>
              setDrafts((previous) => ({
                ...previous,
                [namespace]: { fields, failed },
              }))
            }
            seen={seen}
            onAnswer={(requestId) => setLatestAnswer({ namespace, requestId })}
            onStatus={(value) =>
              setDisplayedStatus(value ? { namespace, value } : null)
            }
            onSettled={() =>
              void client.invalidateQueries({ queryKey: detailKey })
            }
            disabled={!usable || !detail.data || detail.isError}
            questionRef={question}
          />
        ) : null}
        {freshDraft && showFreshDraft ? (
          <>
            <p role="status">
              아직 보내지 않은 입력을 보관하고 있습니다. 새 대화가 준비되면
              옮깁니다. 새로고침 전에는 입력을 복사해 두세요.
            </p>
            <QuestionForm
              value={freshDraft}
              onChange={updateFreshDraft}
              unavailableNote="새 대화가 준비되지 않아 전송하지 않았습니다. 입력은 유지됩니다."
            />
          </>
        ) : null}
      </section>
    </>
  )
}
