import { expect, test } from '@playwright/test'
import { sourceDetail } from '../fixtures/source.ts'

const fixture = '/tests/screen/fixtures/answer.html?case=answered'
const endpoint = 'http://127.0.0.1:8000/sources/**'
const requestId = '00000000-0000-4000-8000-000000000001'

test('selection loads only the same source and supports modal keyboard focus and Escape', async ({
  page,
}) => {
  let calls = 0
  await page.route(endpoint, (route) => {
    calls++
    return route.fulfill({ json: sourceDetail() })
  })
  await page.goto(fixture)
  expect(calls).toBe(0)
  const origin = page.getByRole('button', { name: /출처 1/ })
  await origin.click()
  const dialog = page.getByRole('dialog', { name: '인용한 원문' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: '원문 닫기' })).toBeFocused()
  await expect(
    dialog.getByText('보관된 공식 자료의 인용과 버전을 확인했습니다.'),
  ).toBeVisible()
  await expect(dialog.locator('blockquote')).toHaveText('검사원문')
  const official = dialog.getByRole('link', { name: /공식 법령 원문 보기/ })
  await expect(official).toHaveAttribute(
    'href',
    /^https:\/\/www\.law\.go\.kr\//,
  )
  await expect(official).toHaveAttribute('rel', 'noopener noreferrer')
  for (let index = 0; index < 6; index++) {
    await page.keyboard.press('Tab')
    expect(
      await page.evaluate(() =>
        Boolean(document.activeElement?.closest('dialog')),
      ),
    ).toBe(true)
  }
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(origin).toBeFocused()
  expect(calls).toBe(1)
})

test('failed or replaced lookup preserves the quoted source and official link', async ({
  page,
}) => {
  await page.route(endpoint, (route) =>
    route.fulfill({
      status: 404,
      json: {
        request_id: requestId,
        code: 'not_found',
        retryable: false,
        message: 'hidden provider text',
      },
    }),
  )
  await page.goto(fixture)
  const origin = page.getByRole('button', { name: /출처 1/ })
  await origin.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('alert')).toContainText('그대로 남아 있습니다')
  await expect(dialog.locator('blockquote')).toHaveText('검사원문')
  await expect(
    dialog.getByRole('link', { name: /공식 법령 원문/ }),
  ).toBeVisible()
  await expect(dialog.getByText('hidden provider text')).toHaveCount(0)
  await expect(
    dialog.getByRole('button', { name: '원문 정보 다시 확인' }),
  ).toHaveCount(0)
  await dialog.getByRole('button', { name: '원문 닫기' }).click()
  await expect(origin).toBeFocused()
})

test('wrong source quote is never shown and a manual retry can recover', async ({
  page,
}) => {
  let calls = 0
  await page.route(endpoint, (route) => {
    calls++
    const data = sourceDetail()
    if (calls === 1) data.item.evidence.quote = '다른원문'
    return route.fulfill({ json: data })
  })
  await page.goto(fixture)
  await page.getByRole('button', { name: /출처 1/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('alert')).toBeVisible()
  await expect(dialog.locator('blockquote')).toHaveText('검사원문')
  await expect(dialog.getByText('다른원문')).toHaveCount(0)
  expect(calls).toBe(1)
  await dialog.getByRole('button', { name: '원문 정보 다시 확인' }).click()
  await expect(
    dialog.getByText('보관된 공식 자료의 인용과 버전을 확인했습니다.'),
  ).toBeVisible()
  expect(calls).toBe(2)
})

test('close during lookup cancels its consumer and a late result does not reopen the dialog', async ({
  page,
}) => {
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  let started = false
  let finished = false
  await page.route(endpoint, async (route) => {
    started = true
    await gate
    try {
      await route.fulfill({ json: sourceDetail() })
    } catch {
      /* Request already aborted. */
    }
    finished = true
  })
  await page.goto(fixture)
  const origin = page.getByRole('button', { name: /출처 1/ })
  await origin.click()
  await expect.poll(() => started).toBe(true)
  await expect(page.getByRole('dialog').getByRole('status')).toContainText(
    '확인하고 있습니다',
  )
  await page.keyboard.press('Escape')
  release()
  await expect.poll(() => finished).toBe(true)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(origin).toBeFocused()
})

test('long excerpt stays scrollable in a small viewport and close remains reachable', async ({
  page,
}) => {
  const data = sourceDetail('긴 원문 😀\n'.repeat(300))
  await page.route(endpoint, (route) => route.fulfill({ json: data }))
  await page.setViewportSize({ width: 280, height: 320 })
  await page.goto('/tests/screen/fixtures/answer.html?case=long')
  const origin = page.getByRole('button', { name: /출처 1/ })
  await origin.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.locator('blockquote')).toHaveText(
    data.item.evidence.quote,
  )
  const bounds = await dialog.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    return {
      top: rect.top,
      bottom: rect.bottom,
      viewport: innerHeight,
      overflow: element.scrollWidth > element.clientWidth,
      canScroll: element.scrollHeight > element.clientHeight,
    }
  })
  expect(bounds.top).toBeGreaterThanOrEqual(0)
  expect(bounds.bottom).toBeLessThanOrEqual(bounds.viewport)
  expect(bounds.overflow).toBe(false)
  expect(bounds.canScroll).toBe(true)
  await dialog.evaluate((element) => {
    element.scrollTop = element.scrollHeight
  })
  const close = dialog.getByRole('button', { name: '원문 닫기' })
  await expect(close).toBeInViewport()
  await close.click()
  await expect(origin).toBeFocused()
})
