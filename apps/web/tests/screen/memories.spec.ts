import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import {
  api,
  conversationId,
  installConversations,
  json,
  time,
} from './conversation-fixture.ts'
const memoryId = '50000000-0000-4000-8000-000000000001'
const messageId = '30000000-0000-4000-8000-000000000001'
function memory(version = 1, value = '서울', confirmed = false) {
  return {
    memory_id: memoryId,
    conversation_id: conversationId(1),
    fact_key: 'region',
    version,
    supersedes_version: version > 1 ? version - 1 : null,
    kind: confirmed ? 'confirmed_fact' : 'unconfirmed_information',
    status: confirmed ? 'confirmed' : 'unconfirmed',
    value,
    source: {
      message_id: messageId,
      role: 'user',
      path: ['question'],
      start: 0,
      end: Array.from(value).length,
      quote: value,
    },
    confirmed_by_message_id: confirmed ? messageId : null,
    created_at: time,
  }
}
async function setup(page: Page, initial = memory()) {
  const state = await installConversations(page, { seed: 1, credential: true })
  const data = {
    current: initial,
    changes: [] as Record<string, unknown>[],
    conflict: false,
    failSave: false,
    failSource: false,
    failList: false,
    sources: 0,
    retracted: false,
  }
  await page.route(`${api}/conversations/*/memories**`, async (route) => {
    const request = route.request()
    if (request.method() === 'OPTIONS') return route.fallback()
    const url = new URL(request.url())
    if (url.pathname.endsWith('/changes')) {
      data.changes.push(request.postDataJSON())
      if (data.failSave)
        return json(
          route,
          {
            code: 'upstream_unavailable',
            message: 'private',
            request_id: messageId,
            retryable: true,
          },
          503,
        )
      if (data.conflict) {
        data.conflict = false
        data.current = memory(2, '대구', true)
        return json(
          route,
          {
            code: 'state_conflict',
            message: 'private',
            request_id: messageId,
            retryable: false,
          },
          409,
        )
      }
      const body = request.postDataJSON()
      expect(body.expected_version).toBe(data.current.version)
      data.current = {
        ...memory(
          data.current.version + 1,
          body.value ?? data.current.value,
          true,
        ),
        fact_key: data.current.fact_key,
      }
      if (body.action === 'retract') {
        data.retracted = true
        return json(route, { ...data.current, status: 'retracted' })
      }
      return json(route, data.current)
    }
    if (url.pathname.endsWith('/source')) {
      data.sources++
      if (data.failSource)
        return json(
          route,
          {
            code: 'upstream_unavailable',
            message: 'private',
            request_id: messageId,
            retryable: true,
          },
          503,
        )
      return json(route, {
        memory_id: memoryId,
        version: data.current.version,
        source: data.current.source,
        original_text: data.current.value + '에서 설치하려 합니다.',
      })
    }
    if (data.failList)
      return json(
        route,
        {
          code: 'upstream_unavailable',
          message: 'private',
          request_id: messageId,
          retryable: true,
        },
        503,
      )
    return json(route, {
      items: data.retracted ? [] : [data.current],
      next_after_memory_id: null,
    })
  })
  await page.goto(`/?conversation=${conversationId(1)}`)
  await page.getByRole('button', { name: '조건 목록 열기' }).click()
  return {
    state,
    data,
    panel: page.getByRole('region', { name: '대화의 확인 조건' }),
  }
}

test('correction conflict preserves input, requires review and keeps the original accessible by keyboard at 280px', async ({
  page,
}) => {
  await page.setViewportSize({ width: 280, height: 720 })
  const { state, data, panel } = await setup(page)
  await expect(
    panel.getByText('아직 확인하지 않은 내용', { exact: true }),
  ).toBeVisible()
  const input = panel.getByRole('textbox', { name: '정정할 내용' })
  await input.fill('부산🌞')
  await panel.getByRole('button', { name: '원래 발언 보기' }).focus()
  await page.keyboard.press('Enter')
  await expect(
    panel.getByRole('heading', { name: '내가 남긴 원래 발언' }),
  ).toBeFocused()
  await expect(panel.getByText('서울에서 설치하려 합니다.')).toBeVisible()
  await panel.getByRole('button', { name: '발언 닫기' }).click()
  await expect(
    panel.getByRole('button', { name: '원래 발언 보기' }),
  ).toBeFocused()
  data.conflict = true
  await panel.getByRole('button', { name: '정정 내용 확인·저장' }).click()
  await expect(
    panel.getByRole('button', { name: '최신 내용 검토 완료' }),
  ).toBeVisible()
  await expect(input).toHaveValue('부산🌞')
  await expect(
    panel.getByRole('button', { name: '정정 내용 확인·저장' }),
  ).toBeDisabled()
  await expect(panel.getByText('대구', { exact: true })).toBeVisible()
  expect(data.changes).toHaveLength(1)
  await panel.getByRole('button', { name: '최신 내용 검토 완료' }).click()
  await panel.getByRole('button', { name: '정정 내용 확인·저장' }).click()
  await expect(panel.getByText('변경 내용을 저장했습니다.')).toBeVisible()
  expect(data.changes[1]).toEqual({
    expected_version: 2,
    action: 'correct',
    value: '부산🌞',
  })
  await expect(
    panel.getByText('내가 확인한 사실', { exact: true }),
  ).toBeVisible()
  await input.fill('긴한글'.repeat(701))
  await panel.getByRole('button', { name: '조건 목록 접기' }).click()
  await panel.getByRole('button', { name: '조건 목록 열기' }).click()
  await expect(input).toHaveValue('긴한글'.repeat(701))
  await expect(
    panel.getByRole('button', { name: '정정 내용 확인·저장' }),
  ).toBeDisabled()
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true)
  expect(state.requests.filter((r) => r.path.startsWith('/questions'))).toEqual(
    [],
  )
})

test('save, original and list errors preserve draft and cache and only retry explicitly', async ({
  page,
}) => {
  const { data, panel } = await setup(page)
  const input = panel.getByRole('textbox', { name: '정정할 내용' })
  await input.fill('제주')
  data.failSave = true
  await panel.getByRole('button', { name: '정정 내용 확인·저장' }).click()
  await expect(
    panel.getByText(/수정 중인 입력은 그대로 유지됩니다/),
  ).toBeVisible()
  expect(data.changes).toHaveLength(1)
  await expect(input).toHaveValue('제주')
  data.failSource = true
  await panel.getByRole('button', { name: '원래 발언 보기' }).click()
  await expect(
    panel.getByRole('button', { name: '원래 발언 다시 확인' }),
  ).toBeVisible()
  expect(data.sources).toBe(1)
  data.failSource = false
  await panel.getByRole('button', { name: '원래 발언 다시 확인' }).click()
  await expect(panel.getByText('서울에서 설치하려 합니다.')).toBeVisible()
  await expect(input).toHaveValue('제주')
  data.failList = true
  await panel.getByRole('button', { name: '조건 새로 확인' }).click()
  await expect(
    panel.getByText(
      '이전에 불러온 조건입니다. 최신 상태를 확인하지 못했습니다.',
    ),
  ).toBeVisible()
  await expect(input).toHaveValue('제주')
  expect(data.changes).toHaveLength(1)
})

test('confirmation is explicit and exclusion retains focus after its row disappears', async ({
  page,
}) => {
  const { data, panel } = await setup(page)
  expect(data.changes).toEqual([])
  await panel.getByRole('button', { name: '이 내용이 맞아요' }).click()
  await expect(
    panel.getByText('내가 확인한 사실', { exact: true }),
  ).toBeVisible()
  expect(data.changes).toEqual([{ expected_version: 1, action: 'confirm' }])
  page.once('dialog', (d) => d.accept())
  await panel.getByRole('button', { name: '이 조건 제외' }).click()
  await expect(panel.getByText(/아직 정리된 조건이 없습니다/)).toBeVisible()
  await expect(
    panel.getByRole('heading', { name: '대화의 확인 조건' }),
  ).toBeFocused()
  expect(data.changes[1]).toEqual({ expected_version: 2, action: 'retract' })
})

test('purpose editing uses the existing generation business contract', async ({
  page,
}) => {
  const { data, panel } = await setup(page, {
    ...memory(1, 'self_consumption'),
    fact_key: 'purpose',
  })
  const select = panel.getByRole('combobox', { name: '정정할 내용' })
  await select.selectOption({ label: '전기 판매 사업' })
  await panel.getByRole('button', { name: '정정 내용 확인·저장' }).click()
  await expect(panel.getByText('변경 내용을 저장했습니다.')).toBeVisible()
  expect(data.changes).toEqual([
    { expected_version: 1, action: 'correct', value: 'generation_business' },
  ])
  await expect(
    panel.getByText('전기 판매 사업', { exact: true }).first(),
  ).toBeVisible()
})

test('acknowledged changes remain authoritative when the following list refresh fails', async ({
  page,
}) => {
  const { data, panel } = await setup(page)
  data.failList = true
  await panel.getByRole('textbox', { name: '정정할 내용' }).fill('부산')
  await panel.getByRole('button', { name: '정정 내용 확인·저장' }).click()
  await expect(
    panel.getByText(
      '이전에 불러온 조건입니다. 최신 상태를 확인하지 못했습니다.',
    ),
  ).toBeVisible()
  await expect(
    panel.getByRole('paragraph').filter({ hasText: /^부산$/ }),
  ).toBeVisible()
  await expect(
    panel.getByText('내가 확인한 사실', { exact: true }),
  ).toBeVisible()
  await expect(
    panel.getByRole('button', { name: '이 내용이 맞아요' }),
  ).toHaveCount(0)
  page.once('dialog', (dialog) => dialog.accept())
  await panel.getByRole('button', { name: '이 조건 제외' }).click()
  await expect(
    panel.getByText('이 조건을 확인 사실에서 제외했습니다.'),
  ).toBeVisible()
  await expect(panel.getByRole('textbox', { name: '정정할 내용' })).toHaveCount(
    0,
  )
  expect(data.changes).toHaveLength(2)
})
