// Test-only page, absent from the production entry point and build.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { sourceDetail } from '../../fixtures/source.ts'
import { createRoot } from 'react-dom/client'
import { parseAnswer } from '../../../src/api/answers.ts'
import { AnswerView } from '../../../src/components/AnswerView.tsx'

const mode = new URLSearchParams(location.search).get('case') ?? 'empty'
const source = sourceDetail(
  mode === 'long' ? '긴 원문 😀\n'.repeat(300) : undefined,
)
const context = {
  request_id: '00000000-0000-4000-8000-000000000001',
  as_of: '2026-12-01',
}
const examples: Record<string, unknown> = {
  answered: {
    ...context,
    status: 'answered',
    claims: [
      {
        text: '합성 화면 검사 문장입니다. <script>예시는 실행되지 않습니다.</script>',
        evidence_ids: [
          source.item.evidence.evidence_id,
          source.item.evidence.evidence_id,
        ],
      },
    ],
    evidence: [source.item.evidence],
  },
  clarification: {
    ...context,
    status: 'needs_clarification',
    questions: ['설치 목적과 사건이 발생한 날짜를 알려 주세요.'],
  },
  missing: { ...context, status: 'insufficient_evidence', reason: 'not_found' },
  conflict: {
    ...context,
    status: 'insufficient_evidence',
    reason: 'conflicting_sources',
  },
  historical: {
    ...context,
    as_of: '2020-03-01',
    status: 'insufficient_evidence',
    reason: 'unsupported_date',
  },
  outside: {
    ...context,
    status: 'out_of_scope',
    explanation: '이 합성 검사 질문은 지원 범위 밖입니다.',
  },
}
const queryClient = new QueryClient()
const key = mode === 'long' ? 'answered' : mode
const answer = examples[key] ? parseAnswer(examples[key]) : null
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={queryClient}>
    <main>
      <h1>답변 화면 검사</h1>
      <p>화면 검사 예시입니다. 실제 답변이 아닙니다.</p>
      <AnswerView answer={answer} apiBaseUrl="http://127.0.0.1:8000" />
    </main>
  </QueryClientProvider>,
)
