import { expect, test } from '@playwright/test'

// These responses are transport fixtures, not live results or legal evaluation data.
test('does not call the API until requested and supports keyboard navigation', async ({
  page,
}) => {
  const requests: string[] = []
  await page.route('http://127.0.0.1:8000/**', (route) => {
    requests.push(route.request().url())
    return route.abort()
  })
  await page.goto('/')
  await expect(
    page.getByRole('heading', { name: '태양광 법률 안내' }),
  ).toBeVisible()
  await expect(page.getByText('내부 개발·평가용')).toBeVisible()
  expect(requests).toEqual([])
  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: '본문으로 이동' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('main')).toBeFocused()
  for (const width of [280, 375, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true)
  }
})

test('shows progress, prevents duplicates, and displays a verified ready result', async ({
  page,
}) => {
  let release: () => void = () => {}
  const waiting = new Promise<void>((resolve) => {
    release = resolve
  })
  let healthCalls = 0
  await page.route('http://127.0.0.1:8000/health', async (route) => {
    healthCalls++
    await waiting
    await route.fulfill({ json: { status: 'ok' } })
  })
  await page.route('http://127.0.0.1:8000/ready', (route) =>
    route.fulfill({ json: { status: 'ready', database: 'ok' } }),
  )
  await page.goto('/')
  await page.getByRole('button', { name: '연결 확인' }).click()
  await expect(page.getByRole('button', { name: '확인 중…' })).toBeDisabled()
  await expect(page.getByRole('status')).toContainText('확인하고 있습니다')
  release()
  await expect(page.getByRole('status')).toContainText(
    '서버와 데이터베이스에 연결되었습니다',
  )
  expect(healthCalls).toBe(1)
})

test('failed request is not retried automatically and user can retry', async ({
  page,
}) => {
  let calls = 0
  await page.route('http://127.0.0.1:8000/health', (route) => {
    calls++
    return route.fulfill({ status: 503, body: 'untrusted upstream diagnostic' })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '연결 확인' }).click()
  await expect(page.getByRole('status')).toContainText('연결하지 못했습니다')
  expect(calls).toBe(1)
  await expect(page.getByText('untrusted upstream diagnostic')).toHaveCount(0)
  await page.getByRole('button', { name: '연결 확인' }).click()
  await expect.poll(() => calls).toBe(2)
})
