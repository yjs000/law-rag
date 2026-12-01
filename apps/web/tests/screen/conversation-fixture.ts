import type { Page, Route } from '@playwright/test'

export const api = 'http://127.0.0.1:8000'
export const ownerId = '20000000-0000-4000-8000-000000000001'
export const token = 'A'.repeat(43)
export const credentialKey = `law-rag:owner:v1:${encodeURIComponent(api)}`
export const time = '2026-12-01T12:00:00Z'
export const conversationId = (number: number) =>
  `10000000-0000-4000-8000-${String(number).padStart(12, '0')}`
export function frame(event: Record<string, unknown>) {
  return `id: ${event.request_id}:${event.sequence}\nevent: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`
}
export async function json(route: Route, value: unknown, status = 200) {
  return route.fulfill({
    status,
    json: value,
    headers: { 'Access-Control-Allow-Origin': '*' },
  })
}
export async function installConversations(
  page: Page,
  options: { seed?: number; credential?: boolean } = {},
) {
  const conversations = Array.from(
    { length: options.seed ?? 0 },
    (_, index) => ({
      conversation_id: conversationId(index + 1),
      created_at: new Date(Date.parse(time) + index * 1000).toISOString(),
    }),
  ).reverse()
  const records = new Map<string, unknown[]>()
  const submissions = new Map<string, Record<string, unknown>>()
  const requests: { method: string; path: string }[] = []
  let issues = 0
  if (options.credential)
    await page.addInitScript(
      ({ key, token }) => {
        if (!localStorage.getItem(key))
          localStorage.setItem(
            key,
            JSON.stringify({ version: 1, credential: token }),
          )
      },
      { key: credentialKey, token },
    )
  await page.route(`${api}/**`, async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    requests.push({ method: request.method(), path: url.pathname })
    if (request.method() === 'OPTIONS')
      return route.fulfill({
        status: 204,
        headers: {
          'Access-Control-Allow-Origin': '*',
          'Access-Control-Allow-Methods': 'GET,POST',
          'Access-Control-Allow-Headers':
            'Content-Type,Authorization,Idempotency-Key',
        },
      })
    if (url.pathname === '/anonymous-owners' && request.method() === 'POST') {
      issues++
      return json(route, { credential: token }, 201)
    }
    if (url.pathname === '/anonymous-owners/current')
      return json(route, { owner_id: ownerId })
    if (url.pathname === '/conversations') {
      if (request.method() === 'POST') {
        const item = {
          conversation_id: conversationId(conversations.length + 1),
          created_at: new Date(
            Date.parse(time) + conversations.length * 1000,
          ).toISOString(),
        }
        conversations.unshift(item)
        return json(route, item, 201)
      }
      const offset = Number(
        url.searchParams.get('cursor')?.replace('page-', '') ?? 0,
      )
      return json(route, {
        items: conversations.slice(offset, offset + 20),
        next_cursor:
          conversations.length > offset + 20 ? `page-${offset + 20}` : null,
      })
    }
    const lookup =
      /^\/conversations\/([a-f0-9-]+)\/submissions\/([a-f0-9-]+)$/.exec(
        url.pathname,
      )
    if (lookup) {
      const status = submissions.get(`${lookup[1]}:${lookup[2]}`)
      return status
        ? json(route, status)
        : json(
            route,
            {
              request_id: ownerId,
              code: 'not_found',
              message: 'hidden',
              retryable: false,
            },
            404,
          )
    }
    const match = /^\/conversations\/([a-f0-9-]+)$/.exec(url.pathname)
    if (match) {
      const item = conversations.find(
        (item) => item.conversation_id === match[1],
      )
      if (!item)
        return json(
          route,
          {
            request_id: ownerId,
            code: 'not_found',
            message: 'hidden',
            retryable: false,
          },
          404,
        )
      const rows = records.get(item.conversation_id) ?? []
      const offset = Number(
        url.searchParams.get('cursor')?.replace('page-', '') ?? 0,
      )
      return json(route, {
        ...item,
        messages: rows.slice(offset, offset + 50),
        next_cursor: rows.length > offset + 50 ? `page-${offset + 50}` : null,
      })
    }
    return route.abort()
  })
  return { conversations, records, submissions, requests, issues: () => issues }
}
