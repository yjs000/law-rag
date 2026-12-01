import { expect, test } from '@playwright/test'
import { sourceDetail } from '../fixtures/source.ts'

test.use({ hasTouch: true })

const sources = 'http://127.0.0.1:8000/sources/**'
const api = 'http://127.0.0.1:8000/questions/stream'
const id = '00000000-0000-4000-8000-000000000001'

test('keyboard source retry retains modal focus while its button disappears', async ({
  page,
}) => {
  let calls = 0
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route(sources, async (route) => {
    calls++
    if (calls === 1)
      await route.fulfill({
        status: 503,
        json: {
          request_id: id,
          code: 'upstream_unavailable',
          retryable: true,
          message: 'hidden',
        },
      })
    else {
      await gate
      await route.fulfill({ json: sourceDetail() })
    }
  })
  await page.goto('/tests/screen/fixtures/answer.html?case=answered')
  const origin = page.getByRole('button', { name: /출처 1/ })
  await origin.focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog')
  const retry = dialog.getByRole('button', { name: '원문 정보 다시 확인' })
  await expect(retry).toBeVisible()
  await page.keyboard.press('Tab') // official link
  await page.keyboard.press('Tab') // retry
  await expect(retry).toBeFocused()
  await page.keyboard.press('Enter')
  await expect.poll(() => calls).toBe(2)
  await expect(dialog.getByRole('button', { name: '원문 닫기' })).toBeFocused()
  release()
  await expect(
    dialog.getByText('보관된 공식 자료의 인용과 버전을 확인했습니다.'),
  ).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(origin).toBeFocused()
})

test('small touch viewport supports long input, answer, URL, source and close', async ({
  page,
}) => {
  await page.setViewportSize({ width: 280, height: 320 })
  const questionText =
    '긴한글질문'.repeat(80) + ' https://example.com/' + 'a'.repeat(180)
  const source = sourceDetail('긴한글조문'.repeat(160) + '\n😀')
  const evidence = source.item.evidence
  evidence.title = '긴한글법령이름'.repeat(12)
  const answer = {
    request_id: id,
    as_of: source.as_of,
    status: 'answered',
    claims: [
      {
        text: '화면 검사용 문장입니다. ' + questionText,
        evidence_ids: [evidence.evidence_id],
      },
    ],
    evidence: [evidence],
  }
  await page.route(api, (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      headers: {
        'X-Request-ID': id,
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Expose-Headers': 'X-Request-ID',
      },
      body: `id: ${id}:1\nevent: completed\ndata: ${JSON.stringify({ request_id: id, sequence: 1, event: 'completed', answer })}\n\n`,
    }),
  )
  await page.route(sources, (route) => route.fulfill({ json: source }))
  const noOverflow = async () =>
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true)
  await page.goto('/tests/screen/fixtures/question-page.html')
  const input = page.getByRole('textbox', { name: '궁금한 점' })
  await input.fill(questionText)
  await noOverflow()
  await page.getByRole('button', { name: '질문 보내기' }).tap()
  await expect(page.getByText('확인 결과가 도착했습니다.')).toBeVisible()
  await expect(input).toHaveValue(questionText)
  await noOverflow()
  const origin = page.getByRole('button', { name: /출처 1/ })
  const size = await origin.boundingBox()
  expect(size?.height).toBeGreaterThanOrEqual(44)
  await origin.tap()
  const dialog = page.getByRole('dialog')
  await expect(dialog.locator('blockquote')).toHaveText(evidence.quote)
  await noOverflow()
  expect(await dialog.evaluate((e) => e.scrollWidth <= e.clientWidth)).toBe(
    true,
  )
  await dialog.getByText('자료 정보 더보기').tap()
  await expect(
    dialog.getByText(evidence.version, { exact: true }),
  ).toBeVisible()
  const close = dialog.getByRole('button', { name: '원문 닫기' })
  await expect(close).toBeInViewport()
  await close.tap()
  await expect(origin).toBeFocused()
})
