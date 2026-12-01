import { createParser } from 'eventsource-parser'
import { uuid } from './answers.ts'
import { credentialSchema } from './conversations.ts'
import type { ConversationAccess } from './conversations.ts'
import { eventSchema, phases } from './events.ts'
import type { Progress, Terminal } from './events.ts'
import { ApiError, apiFailure } from './http.ts'
import { questionRequestSchema } from './questions.ts'
import type { QuestionRequest } from './questions.ts'

const MAX_BYTES = 2 * 1024 * 1024
const invalid = () => new ApiError('invalid_response', { retryable: true })

/** Exactly one POST; never reconnect, replay or fall back to another AI request. */
export async function streamQuestion(
  baseUrl: string,
  question: QuestionRequest,
  options: {
    signal?: AbortSignal
    onProgress?: (event: Progress) => void
    timeoutMs?: number
    conversation?: ConversationAccess
    idempotencyKey?: string
  } = {},
): Promise<Terminal> {
  const checked = questionRequestSchema.safeParse(question)
  if (!checked.success) throw new ApiError('invalid_request')
  const timeout = options.timeoutMs ?? 300_000
  if (!Number.isSafeInteger(timeout) || timeout <= 0 || timeout > 300_000)
    throw new ApiError('invalid_request')
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  }
  const url = new URL(`${baseUrl}/questions/stream`)
  if (options.conversation) {
    const access = options.conversation
    if (
      !uuid.safeParse(access.conversationId).success ||
      !uuid.safeParse(access.ownerId).success ||
      !credentialSchema.safeParse(access.credential).success ||
      !uuid.safeParse(options.idempotencyKey).success
    )
      throw new ApiError('invalid_request')
    url.searchParams.set('conversation_id', access.conversationId)
    headers.Authorization = `Bearer ${access.credential}`
    headers['Idempotency-Key'] = options.idempotencyKey!
  } else if (options.idempotencyKey !== undefined)
    throw new ApiError('invalid_request')
  options.signal?.throwIfAborted()
  const transport = new AbortController()
  const signal = AbortSignal.any([
    transport.signal,
    AbortSignal.timeout(timeout),
    ...(options.signal ? [options.signal] : []),
  ])
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
  try {
    const response = await fetch(url.toString(), {
      method: 'POST',
      body: JSON.stringify(checked.data),
      headers,
      credentials: 'omit',
      cache: 'no-store',
      redirect: 'error',
      signal,
    })
    if (!response.ok) {
      let data: unknown
      try {
        data = await response.json()
      } catch {
        /* Fixed platform failures need no raw body. */
      }
      throw apiFailure(response, data)
    }
    const request = uuid.safeParse(response.headers.get('X-Request-ID'))
    if (
      !request.success ||
      !response.body ||
      response.headers
        .get('Content-Type')
        ?.split(';')[0]
        .trim()
        .toLowerCase() !== 'text/event-stream'
    )
      throw invalid()
    const state: {
      terminal: Terminal | null
      sequence: number
      phase: number
    } = { terminal: null, sequence: 0, phase: -1 }
    const parser = createParser({
      maxBufferSize: MAX_BYTES,
      onEvent(message) {
        if (state.terminal) return // First terminal wins, independent of chunk grouping.
        const event = eventSchema.safeParse(JSON.parse(message.data) as unknown)
        if (!event.success) throw invalid()
        const value = event.data
        if (
          value.request_id !== request.data ||
          value.sequence !== state.sequence + 1 ||
          message.event !== value.event ||
          message.id !== `${request.data}:${value.sequence}`
        )
          throw invalid()
        state.sequence = value.sequence
        if (value.event === 'progress') {
          const phase = phases.indexOf(value.phase)
          if (phase <= state.phase) throw invalid()
          state.phase = phase
          options.onProgress?.(value)
        } else state.terminal = value
      },
      onError() {
        if (!state.terminal) throw invalid()
      },
      // Comments and retry hints do not authorize a reconnect or additional POST.
    })
    reader = response.body.getReader()
    const decoder = new TextDecoder('utf-8', { fatal: true })
    let bytes = 0
    while (!state.terminal) {
      const chunk = await reader.read()
      signal.throwIfAborted()
      if (chunk.done) break
      bytes += chunk.value.byteLength
      if (bytes > MAX_BYTES) throw invalid()
      try {
        parser.feed(decoder.decode(chunk.value, { stream: true }))
      } catch {
        throw invalid()
      }
    }
    if (!state.terminal) throw invalid() // EOF is not a completed answer.
    options.signal?.throwIfAborted()
    return state.terminal
  } catch (error) {
    if (options.signal?.aborted) options.signal.throwIfAborted()
    if (signal.aborted) throw new ApiError('timeout', { retryable: true })
    if (error instanceof ApiError) throw error
    throw new ApiError('upstream_unavailable', { retryable: true })
  } finally {
    transport.abort()
    if (reader) {
      try {
        await reader.cancel()
      } catch {
        /* Transport is already closed. */
      }
      reader.releaseLock()
    }
  }
}
