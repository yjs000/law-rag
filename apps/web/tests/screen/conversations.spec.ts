import { expect, test } from '@playwright/test'
import {
  api,
  conversationId,
  frame,
  installConversations,
  time,
} from './conversation-fixture.ts'

// Protocol fixtures only. A separate local API/DB smoke check covers persistence.
test('conversation selection follows URL, reload and back while each draft remains', async ({
  page,
}) => {
  const state = await installConversations(page)
  await page.goto('/')
  await expect(
    page.getByText('새 대화를 시작하거나 목록에서 대화를 선택해 주세요.'),
  ).toBeVisible()
  await page
    .getByRole('button', { name: '새 대화 시작' })
    .evaluate((button) => {
      ;(button as HTMLButtonElement).click()
      ;(button as HTMLButtonElement).click()
    })
  await expect(page).toHaveURL(new RegExp(conversationId(1)))
  await expect(
    page.getByText('아직 질문이 없습니다. 첫 질문을 보내보세요.'),
  ).toBeVisible()
  await page
    .getByRole('textbox', { name: '궁금한 점' })
    .fill('첫 대화의 미전송 입력🌞')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  await expect(page).toHaveURL(new RegExp(conversationId(2)))
  await expect(page.getByRole('textbox', { name: '궁금한 점' })).toHaveValue('')
  await page
    .getByRole('textbox', { name: '궁금한 점' })
    .fill('두 번째 대화 입력')
  await page.locator(`a[href="?conversation=${conversationId(1)}"]`).click()
  await expect(page.getByRole('textbox', { name: '궁금한 점' })).toHaveValue(
    '첫 대화의 미전송 입력🌞',
  )
  await page.goBack()
  await expect(page.getByRole('textbox', { name: '궁금한 점' })).toHaveValue(
    '두 번째 대화 입력',
  )
  await page.goForward()
  await page.reload()
  await expect(page.getByRole('textbox', { name: '궁금한 점' })).toHaveValue(
    '첫 대화의 미전송 입력🌞',
  )
  expect(state.issues()).toBe(1)
  expect(
    state.requests.filter((request) => request.path.startsWith('/questions')),
  ).toEqual([])
})

test('a saved final result survives reload and the stream carries explicit owner and key', async ({
  page,
}) => {
  const state = await installConversations(page)
  const requestId = '00000000-0000-4000-8000-000000000001'
  let posts = 0
  await page.route(`${api}/questions/stream*`, async (route) => {
    if (route.request().method() === 'OPTIONS') return route.fallback()
    posts++
    expect(route.request().headers().authorization).toMatch(
      /^Bearer [A-Za-z0-9_-]{43}$/,
    )
    expect(route.request().headers()['idempotency-key']).toMatch(
      /^[a-f0-9-]{36}$/,
    )
    const input = route.request().postDataJSON()
    const id = new URL(route.request().url()).searchParams.get(
      'conversation_id',
    )!
    const terminal = {
      request_id: requestId,
      sequence: 2,
      event: 'completed',
      answer: {
        request_id: requestId,
        as_of: '2026-12-01',
        status: 'needs_clarification',
        questions: ['어느 지역에 설치하실 계획인가요?'],
      },
    }
    state.records.set(id, [
      {
        message_id: '30000000-0000-4000-8000-000000000001',
        ordinal: 1,
        created_at: time,
        role: 'user',
        payload: input,
        execution: {
          request_id: requestId,
          state: 'completed',
          started_at: time,
          finished_at: time,
        },
      },
      {
        message_id: '30000000-0000-4000-8000-000000000002',
        ordinal: 2,
        created_at: time,
        role: 'assistant',
        payload: terminal,
        execution: null,
      },
    ])
    await route.fulfill({
      contentType: 'text/event-stream',
      headers: {
        'X-Request-ID': requestId,
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Expose-Headers': 'X-Request-ID',
      },
      body:
        frame({
          request_id: requestId,
          sequence: 1,
          event: 'progress',
          phase: 'accepted',
        }) + frame(terminal),
    })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  const input = page.getByRole('textbox', { name: '궁금한 점' })
  await input.fill('태양광 설치 질문입니다.')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByText('어느 지역에 설치하실 계획인가요?')).toHaveCount(
    1,
  )
  await page.reload()
  await expect(page.getByText('어느 지역에 설치하실 계획인가요?')).toBeVisible()
  await expect(input).toHaveValue('태양광 설치 질문입니다.')
  expect(posts).toBe(1)
})

test('bounded conversation pages and keyboard selection remain usable at 280px', async ({
  page,
}) => {
  await installConversations(page, { seed: 25, credential: true })
  await page.setViewportSize({ width: 280, height: 640 })
  await page.goto('/')
  const list = page.getByRole('navigation', { name: '저장한 대화' })
  await expect(list.getByRole('link')).toHaveCount(20)
  await page.getByRole('button', { name: '대화 더 보기' }).click()
  await expect(list.getByRole('link')).toHaveCount(25)
  const last = list.getByRole('link').last()
  await last.focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(new RegExp(conversationId(1)))
  await expect(page.getByRole('heading', { name: '선택한 대화' })).toBeFocused()
  await expect(page.getByRole('heading', { name: '선택한 대화' })).toBeVisible()
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true)
})

test('stored record refresh keeps an already-open source dialog and a single visible answer', async ({
  page,
}) => {
  const { sourceDetail } = await import('../fixtures/source.ts')
  const { json } = await import('./conversation-fixture.ts')
  const state = await installConversations(page)
  const source = sourceDetail()
  const id = '00000000-0000-4000-8000-000000000001'
  let recorded = false
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route(`${api}/sources/**`, (route) => json(route, source))
  await page.route(
    `${api}/conversations/${conversationId(1)}*`,
    async (route) => {
      if (route.request().method() === 'OPTIONS') return route.fallback()
      if (recorded) await gate
      const item = state.conversations.find(
        (item) => item.conversation_id === conversationId(1),
      )!
      return json(route, {
        ...item,
        messages: state.records.get(conversationId(1)) ?? [],
        next_cursor: null,
      })
    },
  )
  await page.route(`${api}/questions/stream*`, async (route) => {
    if (route.request().method() === 'OPTIONS') return route.fallback()
    const answer = {
      request_id: id,
      as_of: source.as_of,
      status: 'answered',
      claims: [
        {
          text: '원문 연결 검사용 문장입니다.',
          evidence_ids: [source.item.evidence.evidence_id],
        },
      ],
      evidence: [source.item.evidence],
    }
    const terminal = { request_id: id, sequence: 2, event: 'completed', answer }
    state.records.set(conversationId(1), [
      {
        message_id: '30000000-0000-4000-8000-000000000001',
        ordinal: 1,
        created_at: time,
        role: 'user',
        payload: route.request().postDataJSON(),
        execution: {
          request_id: id,
          state: 'completed',
          started_at: time,
          finished_at: time,
        },
      },
      {
        message_id: '30000000-0000-4000-8000-000000000002',
        ordinal: 2,
        created_at: time,
        role: 'assistant',
        payload: terminal,
        execution: null,
      },
    ])
    recorded = true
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
        }) + frame(terminal),
    })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '새 대화 시작' }).click()
  await page.getByRole('textbox', { name: '궁금한 점' }).fill('출처 확인 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  const origin = page.getByRole('button', { name: /출처 1/ })
  await origin.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  release()
  await expect(page.getByText('내가 남긴 내용')).toBeVisible()
  await expect(dialog).toBeVisible()
  await expect(
    page.getByText('원문 연결 검사용 문장입니다.', { exact: true }),
  ).toHaveCount(1)
  await page.keyboard.press('Escape')
  await expect(origin).toBeFocused()
})
