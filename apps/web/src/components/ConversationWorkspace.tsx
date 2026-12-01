import { useEffect, useRef, useState } from 'react'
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
import { ConversationHistory } from './ConversationHistory.tsx'
import { FailureNotice } from './FailureNotice.tsx'
import { QuestionPage } from './QuestionPage.tsx'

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
}: {
  baseUrl: string
  access: ConversationAccess
  cached: QuestionFields | undefined
  remember: (fields: QuestionFields) => void
  onSettled: () => void
  seen: readonly string[]
  disabled: boolean
  questionRef: Ref<{ cancel: () => void }>
  onAnswer: (requestId: string) => void
}) {
  const [state, setState] = useState(() => {
    try {
      return {
        fields:
          cached ?? readDraft(baseUrl, access.ownerId, access.conversationId),
        error: null as ApiError | null,
      }
    } catch {
      return {
        fields: cached ?? { ...EMPTY_QUESTION_FIELDS },
        error: new ApiError('browser_storage'),
      }
    }
  })
  function change(fields: QuestionFields) {
    remember(fields)
    setState((previous) => ({ ...previous, fields }))
    try {
      writeDraft(baseUrl, access.ownerId, access.conversationId, fields)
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
        <FailureNotice
          error={state.error}
          note="새로고침 전에 입력한 내용을 복사해 두세요."
        />
      ) : null}
      <QuestionPage
        ref={questionRef}
        conversation={access}
        fields={state.fields}
        onChange={change}
        onSettled={onSettled}
        seenRequestIds={seen}
        onAnswer={onAnswer}
        disabled={disabled}
      />
    </>
  )
}

export function ConversationWorkspace({ baseUrl }: { baseUrl: string }) {
  const client = useQueryClient()
  const auth = useAnonymousOwner(baseUrl)
  const [selected, setSelected] = useState(selectedFromUrl)
  const [latestAnswer, setLatestAnswer] = useState<{
    namespace: string
    requestId: string
  } | null>(null)
  const [drafts, setDrafts] = useState<Record<string, QuestionFields>>({})
  const heading = useRef<HTMLHeadingElement>(null)
  const question = useRef<{ cancel: () => void }>(null)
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
        reconcileSubmission(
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
      setSelected(selectedFromUrl())
    }
    window.addEventListener('popstate', back)
    return () => window.removeEventListener('popstate', back)
  }, [])
  useEffect(() => {
    if (selected) heading.current?.focus()
  }, [selected])
  const creating = useMutation({
    mutationFn: async (epoch: number) => {
      const owner = await auth.forNewConversation()
      const conversation = await createConversation(baseUrl, owner.credential)
      return { owner, conversation, epoch }
    },
    onSettled: () => {
      createPending.current = false
    },
    onSuccess: ({ owner, conversation, epoch }) => {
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
    creating.mutate(navigation.current)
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
        {detail.data ? (
          <>
            <ConversationHistory
              messages={messages.filter(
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
        {access ? (
          <DraftQuestion
            key={namespace}
            baseUrl={baseUrl}
            access={access}
            cached={drafts[namespace]}
            remember={(fields) =>
              setDrafts((previous) => ({ ...previous, [namespace]: fields }))
            }
            seen={seen}
            onAnswer={(requestId) => setLatestAnswer({ namespace, requestId })}
            onSettled={() =>
              void client.invalidateQueries({ queryKey: detailKey })
            }
            disabled={!usable || !detail.data || detail.isError}
            questionRef={question}
          />
        ) : null}
      </section>
    </>
  )
}
