// Test-only page, absent from the production entry point and build.
import { createRoot } from 'react-dom/client'
import { parseAnswer } from '../../../src/api/answers.ts'
import { AnswerView } from '../../../src/components/AnswerView.tsx'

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
        evidence_ids: ['e:test', 'e:test'],
      },
    ],
    evidence: [
      {
        evidence_id: 'e:test',
        source_id: 'test-source',
        version: 'test-v1',
        title: '화면 검사용 출처',
        source_url: 'https://www.law.go.kr/LSW/lsInfoP.do?lsId=000299',
        effective_from: '2000-01-01',
        effective_until: null,
        location: { article: '제1조', start: 0, end: 4 },
        quote: '검사원문',
      },
    ],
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
const key = new URLSearchParams(location.search).get('case') ?? 'empty'
const answer = examples[key] ? parseAnswer(examples[key]) : null
createRoot(document.getElementById('root')!).render(
  <main>
    <h1>답변 화면 검사</h1>
    <p>화면 검사 예시입니다. 실제 답변이 아닙니다.</p>
    <AnswerView answer={answer} />
  </main>,
)
