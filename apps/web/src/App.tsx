import { useQuery } from '@tanstack/react-query'
import { checkDatabase, checkHealth } from './api/health'
import { publicEnv } from './config/public-env'

export default function App() {
  const apiBaseUrl = publicEnv.apiBaseUrl
  const health = useQuery({
    queryKey: ['health', apiBaseUrl],
    queryFn: async ({ signal }) => {
      if (!apiBaseUrl) throw new Error('서버 주소가 설정되지 않았습니다.')
      await checkHealth(apiBaseUrl, signal)
      return checkDatabase(apiBaseUrl, signal)
    },
    enabled: false,
    retry: false,
    refetchOnWindowFocus: false,
  })

  const status = !apiBaseUrl
    ? '서버 연결을 준비하고 있습니다.'
    : health.isFetching
      ? '서버 연결을 확인하고 있습니다.'
      : health.isError
        ? '서버에 연결하지 못했습니다. 잠시 후 다시 확인해 주세요.'
        : health.isSuccess
          ? health.data
            ? '서버와 데이터베이스에 연결되었습니다.'
            : '서버에 연결되었습니다. 데이터베이스 연결은 확인하지 못했습니다.'
          : '버튼을 눌러 서버 연결을 확인할 수 있습니다.'

  return (
    <>
      <a className="skip-link" href="#main-content">
        본문으로 이동
      </a>
      <main id="main-content" tabIndex={-1}>
        <p className="eyebrow">내부 개발·평가용</p>
        <h1>태양광 법률 안내</h1>
        <p>공식 근거를 확인할 수 있는 법률정보 서비스를 준비하고 있습니다.</p>
        <p>아직 질문과 답변 기능은 제공하지 않습니다.</p>
        <section aria-labelledby="connection-heading">
          <h2 id="connection-heading">서버 연결</h2>
          <p role="status" aria-live="polite">
            {status}
          </p>
          <button
            type="button"
            disabled={!apiBaseUrl || health.isFetching}
            onClick={() => void health.refetch()}
          >
            {health.isFetching ? '확인 중…' : '연결 확인'}
          </button>
        </section>
      </main>
    </>
  )
}
