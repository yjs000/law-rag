import { expect, test } from '@playwright/test'
import {
  api,
  conversationId,
  frame,
  installConversations,
  json,
  time,
} from './conversation-fixture.ts'
const id = '00000000-0000-4000-8000-000000000001'
const messageId = '30000000-0000-4000-8000-000000000001'
const completed = {
  request_id: id,
  sequence: 2,
  event: 'completed',
  answer: {
    request_id: id,
    as_of: '2026-12-01',
    status: 'needs_clarification',
    questions: ['복원한 이전 질문의 설치 지역을 알려주세요.'],
  },
}

test('read-only status restores a lost terminal outside loaded history without replacing edited input', async ({
  page,
}) => {
  const state = await installConversations(page)
  let posts = 0
  await page.route(`${api}/questions/stream*`, async (route) => {
    if (route.request().method() === 'OPTIONS') return route.fallback()
    posts++
    const request = route.request()
    const conversation = new URL(request.url()).searchParams.get(
      'conversation_id',
    )!
    const key = request.headers()['idempotency-key']!
    state.records.set(
      conversation,
      Array.from({ length: 60 }, (_, index) => ({
        message_id: `40000000-0000-4000-8000-${String(index + 1).padStart(12, '0')}`,
        ordinal: index + 1,
        role: 'user',
        created_at: time,
        execution: null,
        payload: {
          question: `앞선 기록${index}`,
          as_of: null,
          event_date: null,
          purpose: null,
          region: null,
        },
      })),
    )
    state.submissions.set(`${conversation}:${key}`, {
      request_id: id,
      state: 'completed',
      started_at: time,
      finished_at: time,
      user_message_id: messageId,
      question: request.postDataJSON(),
      terminal_event: completed,
    })
    return route.fulfill({
      contentType: 'text/event-stream',
      headers: {
        'X-Request-ID': id,
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Expose-Headers': 'X-Request-ID',
      },
      body: frame({
        request_id: id,
        sequence: 1,
        event: 'progress',
        phase: 'accepted',
      }),
    })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  const input = page.getByRole('textbox', { name: '궁금한 점' })
  await input.fill('연결이 끊긴 원래 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(
    page.getByRole('button', { name: '이전 질문 상태 확인' }),
  ).toBeVisible()
  await input.fill('지금 편집 중인 새 질문🌞')
  await page.getByRole('button', { name: '이전 질문 상태 확인' }).click()
  await expect(
    page.getByText('복원한 이전 질문의 설치 지역을 알려주세요.'),
  ).toBeVisible()
  await expect(input).toHaveValue('지금 편집 중인 새 질문🌞')
  expect(posts).toBe(1)
  expect(
    state.requests.filter((r) => r.path.includes('/submissions/')),
  ).toHaveLength(1)
  await expect(
    page.getByRole('heading', { name: '이전 질문의 처리 확인' }),
  ).toBeFocused()
})

test('missing status permits explicit retry of the original body and key while edits remain', async ({
  page,
}) => {
  const state = await installConversations(page)
  const posts: { body: unknown; key: string }[] = []
  await page.route(`${api}/questions/stream*`, async (route) => {
    if (route.request().method() === 'OPTIONS') return route.fallback()
    posts.push({
      body: route.request().postDataJSON(),
      key: route.request().headers()['idempotency-key']!,
    })
    if (posts.length === 1) return route.abort()
    return route.fulfill({
      contentType: 'text/event-stream',
      headers: {
        'X-Request-ID': id,
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Expose-Headers': 'X-Request-ID',
      },
      body:
        frame({
          request_id: id,
          sequence: 1,
          event: 'progress',
          phase: 'accepted',
        }) + frame(completed),
    })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  const input = page.getByRole('textbox', { name: '궁금한 점' })
  await input.fill('다시 보낼 원문 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(
    page.getByRole('button', { name: '이전 질문 상태 확인' }),
  ).toBeVisible()
  await input.fill('지우면 안 되는 새 입력')
  await page.getByRole('button', { name: '이전 질문 상태 확인' }).click()
  await expect(
    page.getByText(/이 요청의 저장 기록을 찾지 못했습니다/),
  ).toBeVisible()
  expect(posts).toHaveLength(1)
  await page
    .getByRole('button', { name: '이전 질문 그대로 다시 보내기' })
    .click()
  await expect(
    page.getByText('복원한 이전 질문의 설치 지역을 알려주세요.'),
  ).toBeVisible()
  await expect(input).toHaveValue('지우면 안 되는 새 입력')
  expect(posts).toHaveLength(2)
  expect(posts[1]).toEqual(posts[0])
  expect(
    state.requests.filter((r) => r.path.includes('/submissions/')),
  ).toHaveLength(1)
  await expect(
    page.getByRole('heading', { name: '이전 질문의 처리 확인' }),
  ).toBeFocused()
})

test('failed detail refresh preserves cached records, selection and input with only GET retry', async ({
  page,
}) => {
  const state = await installConversations(page)
  let broken = false
  await page.route(`${api}/conversations/${conversationId(1)}*`, (route) => {
    if (route.request().method() === 'OPTIONS') return route.fallback()
    return broken
      ? json(
          route,
          {
            request_id: id,
            code: 'upstream_unavailable',
            message: 'private',
            retryable: true,
          },
          503,
        )
      : route.fallback()
  })
  await page.goto('/')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  state.records.set(conversationId(1), [
    {
      message_id: messageId,
      ordinal: 1,
      role: 'user',
      created_at: time,
      execution: null,
      payload: {
        question: '보존할 기존 질문',
        as_of: null,
        event_date: null,
        purpose: null,
        region: null,
      },
    },
  ])
  await page.getByRole('button', { name: '대화 기록 새로 확인' }).click()
  await expect(page.getByText('보존할 기존 질문')).toBeVisible()
  const input = page.getByRole('textbox', { name: '궁금한 점' })
  await input.fill('미전송 입력')
  broken = true
  await page.getByRole('button', { name: '대화 기록 새로 확인' }).click()
  await expect(
    page.getByText(
      '이전에 불러온 기록입니다. 최신 상태를 확인하지 못했습니다.',
    ),
  ).toBeVisible()
  await expect(page.getByText('보존할 기존 질문')).toBeVisible()
  await expect(input).toHaveValue('미전송 입력')
  await expect(page).toHaveURL(new RegExp(conversationId(1)))
  broken = false
  await page.getByRole('button', { name: '기록 다시 불러오기' }).click()
  await expect(page.getByRole('button', { name: '질문 보내기' })).toBeEnabled()
  expect(
    state.requests.filter((request) => request.path.startsWith('/questions')),
  ).toEqual([])
})

test('draft storage failure survives navigation and can be saved again without trimming', async ({
  page,
}) => {
  await installConversations(page)
  await page.setViewportSize({ width: 280, height: 720 })
  await page.goto('/')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  await page.evaluate(() => {
    const original = Storage.prototype.setItem
    Object.defineProperty(window, 'restoreDraftStorage', {
      value: () => {
        Storage.prototype.setItem = original
      },
    })
    Storage.prototype.setItem = function (key, value) {
      if (key.startsWith('law-rag:draft:')) throw new Error('quota')
      return original.call(this, key, value)
    }
  })
  const original = '긴한글입력'.repeat(801)
  const input = page.getByRole('textbox', { name: '궁금한 점' })
  await input.fill(original)
  await expect(
    page.getByRole('button', { name: '입력 보관 다시 시도' }),
  ).toBeVisible()
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  await expect(page).toHaveURL(new RegExp(conversationId(2)))
  await page.locator(`a[href="?conversation=${conversationId(1)}"]`).click()
  await expect(input).toHaveValue(original)
  await expect(
    page.getByRole('button', { name: '입력 보관 다시 시도' }),
  ).toBeVisible()
  await page.evaluate(() => {
    ;(
      window as unknown as { restoreDraftStorage: () => void }
    ).restoreDraftStorage()
  })
  await page.getByRole('button', { name: '입력 보관 다시 시도' }).click()
  await expect(
    page.getByRole('button', { name: '입력 보관 다시 시도' }),
  ).toHaveCount(0)
  await page.reload()
  await expect(input).toHaveValue(original)
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true)
})

test('running and unavailable status require manual GET and never repost', async ({
  page,
}) => {
  const state = await installConversations(page)
  let posts = 0,
    gets = 0
  await page.route(`${api}/questions/stream*`, async (route) => {
    if (route.request().method() === 'OPTIONS') return route.fallback()
    posts++
    return route.fulfill({
      contentType: 'text/event-stream',
      headers: {
        'X-Request-ID': id,
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Expose-Headers': 'X-Request-ID',
      },
      body: frame({
        request_id: id,
        sequence: 1,
        event: 'progress',
        phase: 'accepted',
      }),
    })
  })
  await page.route(`${api}/conversations/*/submissions/*`, (route) => {
    if (route.request().method() === 'OPTIONS') return route.fallback()
    gets++
    return gets === 1
      ? json(route, {
          request_id: id,
          state: 'running',
          started_at: time,
          finished_at: null,
          user_message_id: messageId,
          question: {
            question: '처리 중 원문',
            as_of: null,
            event_date: null,
            purpose: null,
            region: null,
          },
          terminal_event: null,
        })
      : json(
          route,
          {
            request_id: id,
            code: 'upstream_unavailable',
            message: 'private',
            retryable: true,
          },
          503,
        )
  })
  await page.goto('/')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  const input = page.getByRole('textbox', { name: '궁금한 점' })
  await input.fill('처리 중 원문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  const check = page.getByRole('button', { name: '이전 질문 상태 확인' })
  await check.click()
  await expect(page.getByText(/이전 질문이 아직 처리 중입니다/)).toBeVisible()
  await input.fill('추가로 편집한 내용')
  await check.click()
  await expect(input).toHaveValue('추가로 편집한 내용')
  await expect(check).toBeEnabled()
  await expect(
    page.getByRole('button', { name: '이전 질문 그대로 다시 보내기' }),
  ).toHaveCount(0)
  expect(posts).toBe(1)
  expect(gets).toBe(2)
  expect(state.issues()).toBe(1)
})

test('invalid credential never rotates automatically and an explicit fresh start preserves unsent input', async ({
  page,
}) => {
  const state = await installConversations(page)
  let invalid = false
  await page.route(`${api}/conversations/${conversationId(1)}*`, (route) => {
    if (route.request().method() === 'OPTIONS' || !invalid)
      return route.fallback()
    return json(
      route,
      {
        request_id: id,
        code: 'unauthorized',
        message: 'private',
        retryable: false,
      },
      401,
    )
  })
  await page.goto('/')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  const input = page.getByRole('textbox', { name: '궁금한 점' })
  await input.fill('자격정보 오류에도 남길 입력🌞')
  invalid = true
  await page.getByRole('button', { name: '대화 기록 새로 확인' }).click()
  const fresh = page.getByRole('button', { name: '새 대화 정보로 다시 시작' })
  await expect(fresh).toBeVisible()
  expect(state.issues()).toBe(1)
  page.once('dialog', (dialog) => dialog.dismiss())
  await fresh.click()
  await expect(input).toHaveValue('자격정보 오류에도 남길 입력🌞')
  expect(state.issues()).toBe(1)
  page.once('dialog', (dialog) => dialog.accept())
  await fresh.click()
  await expect(page).toHaveURL(new RegExp(conversationId(2)))
  await expect(input).toHaveValue('자격정보 오류에도 남길 입력🌞')
  expect(state.issues()).toBe(2)
  expect(
    state.requests.filter(
      (r) => r.method === 'DELETE' || r.path.startsWith('/questions'),
    ),
  ).toEqual([])
})
