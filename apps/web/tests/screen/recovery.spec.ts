import { expect, test } from '@playwright/test'
import { sourceDetail } from '../fixtures/source.ts'

const id = '00000000-0000-4000-8000-000000000001'
const api = 'http://127.0.0.1:8000/questions/stream'
const sources = 'http://127.0.0.1:8000/sources/**'
const fixture = '/tests/screen/fixtures/answer.html?case=answered'
function frame(value: Record<string, unknown>) {
  return `id: ${value.request_id}:${value.sequence}\nevent: ${value.event}\ndata: ${JSON.stringify(value)}\n\n`
}

test('rate wait permits edits, blocks submissions, and expiry never sends automatically', async ({
  page,
}) => {
  await page.clock.install()
  let calls = 0
  await page.route(api, (route) => {
    calls++
    const value =
      calls === 1
        ? {
            request_id: id,
            sequence: 1,
            event: 'failed',
            code: 'rate_limited',
            retryable: true,
            retry_after_seconds: 3,
          }
        : {
            request_id: id,
            sequence: 1,
            event: 'completed',
            answer: {
              request_id: id,
              as_of: '2026-12-01',
              status: 'insufficient_evidence',
              reason: 'not_found',
            },
          }
    return route.fulfill({
      contentType: 'text/event-stream',
      headers: {
        'X-Request-ID': id,
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Expose-Headers': 'X-Request-ID',
      },
      body: frame(value),
    })
  })
  await page.goto('/tests/screen/fixtures/question-page.html')
  const question = page.getByRole('textbox', { name: '궁금한 점' })
  await question.fill('처음 질문')
  await page.getByText('설치 정보·날짜 추가').click()
  await page
    .getByLabel('설치 목적', { exact: true })
    .selectOption('self_consumption')
  await page.getByLabel('지역 (시·군·구)').fill('경기')
  await page.getByLabel('법률을 확인할 기준일').fill('2026-12-01')
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(page.getByRole('timer')).toContainText('3초')
  await question.fill('수정한 질문😀')
  await expect(
    page.getByRole('button', { name: '잠시 후 다시 시도' }),
  ).toBeDisabled()
  await page.locator('form').evaluate((element) => {
    if (!(element instanceof HTMLFormElement)) throw new Error('Expected form')
    element.requestSubmit()
  })
  expect(calls).toBe(1)
  await page.clock.fastForward(3001)
  await expect(page.getByRole('button', { name: '질문 보내기' })).toBeEnabled()
  expect(calls).toBe(1)
  await page.getByRole('button', { name: '질문 보내기' }).click()
  await expect(
    page.getByRole('heading', { name: '답변을 유보합니다' }),
  ).toBeVisible()
  await expect(
    page.getByText(/공식 근거를 충분히 찾지 못했습니다/),
  ).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(question).toHaveValue('수정한 질문😀')
  await expect(page.getByLabel('설치 목적', { exact: true })).toHaveValue(
    'self_consumption',
  )
  await expect(page.getByLabel('지역 (시·군·구)')).toHaveValue('경기')
  await expect(page.getByLabel('법률을 확인할 기준일')).toHaveValue(
    '2026-12-01',
  )
  expect(calls).toBe(2)
})

test('source wait expires without fetching and rapid retries share one active GET', async ({
  page,
}) => {
  await page.clock.install()
  let calls = 0
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route(sources, async (route) => {
    calls++
    if (calls === 1)
      await route.fulfill({
        status: 429,
        json: {
          request_id: id,
          code: 'rate_limited',
          retryable: true,
          retry_after_seconds: 3,
          message: 'hidden diagnostic',
        },
      })
    else {
      await gate
      await route.fulfill({ json: sourceDetail() })
    }
  })
  await page.goto(fixture)
  await page.getByRole('button', { name: /출처 1/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('timer')).toContainText('3초')
  const retry = dialog.getByRole('button', { name: '원문 정보 다시 확인' })
  await expect(retry).toBeDisabled()
  await page.clock.fastForward(3001)
  await expect(retry).toBeEnabled()
  expect(calls).toBe(1)
  await retry.evaluate((element) => {
    if (!(element instanceof HTMLButtonElement))
      throw new Error('Expected retry button')
    element.click()
    element.click()
  })
  await expect.poll(() => calls).toBe(2)
  release()
  await expect(
    dialog.getByText('보관된 공식 자료의 인용과 버전을 확인했습니다.'),
  ).toBeVisible()
  expect(calls).toBe(2)
})

test('a failed source recheck keeps cached metadata explicitly marked as previous', async ({
  page,
}) => {
  let calls = 0
  await page.route(sources, (route) => {
    calls++
    return calls === 1
      ? route.fulfill({ json: sourceDetail() })
      : route.fulfill({
          status: 503,
          json: {
            request_id: id,
            code: 'upstream_unavailable',
            retryable: true,
            message: 'hidden',
          },
        })
  })
  await page.goto(fixture)
  const origin = page.getByRole('button', { name: /출처 1/ })
  await origin.click()
  await expect(
    page
      .getByRole('dialog')
      .getByText('보관된 공식 자료의 인용과 버전을 확인했습니다.'),
  ).toBeVisible()
  await page.keyboard.press('Escape')
  await origin.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('alert')).toContainText('그대로 남아 있습니다')
  await expect(dialog.getByText(/이전에 확인한 자료 정보/)).toBeVisible()
  await expect(
    dialog.locator('time[datetime="2026-11-30T15:01:00Z"]'),
  ).toBeVisible()
  await expect(dialog.locator('blockquote')).toHaveText('검사원문')
  expect(calls).toBe(2)
})

test('an overnight tab retains the server date without claiming an old answer is current', async ({
  page,
}) => {
  await page.clock.install({ time: new Date('2026-11-30T15:00:00Z') })
  await page.goto(fixture)
  await expect(page.locator('time')).toHaveAttribute('datetime', '2026-12-01')
  await page.clock.fastForward(24 * 60 * 60 * 1000)
  await expect(page.locator('time')).toHaveText('2026-12-01')
  await expect(page.getByText(/현재 기준/)).toHaveCount(0)
})
