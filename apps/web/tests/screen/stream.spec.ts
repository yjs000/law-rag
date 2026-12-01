import { expect, test } from '@playwright/test'
import type { Route } from '@playwright/test'

const api = 'http://127.0.0.1:8000/questions/stream'
const firstId = '00000000-0000-4000-8000-000000000001'
const secondId = '00000000-0000-4000-8000-000000000002'
function frame(event: Record<string, unknown>) {
  return `id: ${event.request_id}:${event.sequence}\nevent: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`
}
function answer(id: string, text: string) {
  return (
    frame({
      request_id: id,
      sequence: 1,
      event: 'progress',
      phase: 'accepted',
    }) +
    frame({
      request_id: id,
      sequence: 2,
      event: 'completed',
      answer: {
        request_id: id,
        as_of: '2026-12-01',
        status: 'needs_clarification',
        questions: [text],
      },
    })
  )
}
async function fulfill(route: Route, body: string, id = firstId) {
  await route.fulfill({
    body,
    contentType: 'text/event-stream',
    headers: {
      'X-Request-ID': id,
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Expose-Headers': 'X-Request-ID,Retry-After',
    },
  })
}
async function preflight(route: Route) {
  if (route.request().method() !== 'OPTIONS') return false
  await route.fulfill({
    status: 204,
    headers: {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Methods': 'POST',
      'Access-Control-Allow-Headers': 'Content-Type',
    },
  })
  return true
}

// All payloads are protocol fixtures; no API, model or legal accuracy evaluation.
test('one POST shows progress then a validated result and preserves the question', async ({
  page,
}) => {
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  let calls = 0
  await page.route(api, async (route) => {
    if (await preflight(route)) return
    calls++
    expect(route.request().postDataJSON().question).toBe('  원래 질문😀  ')
    await gate
    await fulfill(route, answer(firstId, '설치 시점을 알려 주세요.'))
  })
  await page.goto('/tests/screen/fixtures/question-page.html')
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('  원래 질문😀  ')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByText('질문을 보내고 있습니다.')).toBeVisible()
  await expect(page.getByRole('button', { name: '요청 취소' })).toBeEnabled()
  await page.locator('form').evaluate((element) => {
    if (!(element instanceof HTMLFormElement)) throw new Error('Expected form')
    element.requestSubmit()
  })
  release()
  await expect(
    page.getByRole('heading', { name: '추가로 알려 주세요' }),
  ).toBeVisible()
  await expect(page.getByText('설치 시점을 알려 주세요.')).toBeVisible()
  await expect(question).toHaveValue('  원래 질문😀  ')
  await expect(page.getByRole('button', { name: '요청 취소' })).toHaveCount(0)
  expect(calls).toBe(1)
})

test('failed new question retains the earlier verified result and input', async ({
  page,
}) => {
  let calls = 0
  await page.route(api, async (route) => {
    if (await preflight(route)) return
    calls++
    if (calls === 1)
      await fulfill(route, answer(firstId, '이전에 확인한 추가 질문입니다.'))
    else
      await fulfill(
        route,
        frame({
          request_id: secondId,
          sequence: 1,
          event: 'failed',
          code: 'rate_limited',
          retryable: true,
          retry_after_seconds: 3,
        }),
        secondId,
      )
  })
  await page.goto('/tests/screen/fixtures/question-page.html')
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('첫 번째 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByText('이전에 확인한 추가 질문입니다.')).toBeVisible()
  await question.fill('새로운 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByRole('alert')).toContainText('요청이 많습니다')
  await expect(page.getByRole('timer')).toContainText('3초')
  await expect(question).toHaveValue('새로운 질문')
  await expect(page.getByText('답변한 질문: 첫 번째 질문')).toBeVisible()
  await expect(page.getByText('이전에 확인한 추가 질문입니다.')).toBeVisible()
  expect(calls).toBe(2)
})

test('cancelled old response cannot overwrite a later request', async ({
  page,
}) => {
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  let calls = 0
  let lateHandled = false
  await page.route(api, async (route) => {
    if (await preflight(route)) return
    calls++
    if (calls === 1) {
      await gate
      try {
        await fulfill(route, answer(firstId, '늦게 도착한 이전 결과'))
      } catch {
        /* The browser already aborted it. */
      }
      lateHandled = true
    } else
      await fulfill(route, answer(secondId, '새 요청의 확인 결과'), secondId)
  })
  await page.goto('/tests/screen/fixtures/question-page.html')
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('취소할 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect.poll(() => calls).toBe(1)
  await page.getByRole('button', { name: '요청 취소' }).click()
  await expect(
    page.getByText('요청을 중단했습니다. 입력한 질문은 그대로 남아 있습니다.'),
  ).toBeVisible()
  await expect(question).toHaveValue('취소할 질문')
  await expect(page.getByRole('button', { name: '질문 보내기' })).toBeEnabled()
  await question.fill('새 요청 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByText('새 요청의 확인 결과')).toBeVisible()
  release()
  await expect.poll(() => lateHandled).toBe(true)
  await expect(page.getByText('늦게 도착한 이전 결과')).toHaveCount(0)
  await expect(page.getByText('답변한 질문: 새 요청 질문')).toBeVisible()
  expect(calls).toBe(2)
})

test('pre-stream AI disabled is shown without clearing or retrying input', async ({
  page,
}) => {
  let calls = 0
  await page.route(api, async (route) => {
    if (await preflight(route)) return
    calls++
    await route.fulfill({
      status: 503,
      json: {
        request_id: firstId,
        code: 'ai_disabled',
        retryable: false,
        message: 'hidden diagnostic',
      },
      headers: { 'Access-Control-Allow-Origin': '*' },
    })
  })
  await page.goto('/tests/screen/fixtures/question-page.html')
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('유지할 질문')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByRole('alert')).toContainText(
    '현재 답변 기능을 사용할 수 없습니다',
  )
  await expect(question).toHaveValue('유지할 질문')
  await expect(page.getByText('hidden diagnostic')).toHaveCount(0)
  expect(calls).toBe(1)
})
