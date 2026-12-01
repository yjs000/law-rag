# law-rag-web

일반 사용자를 위한 태양광 법률정보 웹. 공식 자료 검색·인용 검증을 거친 단일 질문/SSE 답변과 원문 조회를 구현했다.
현재는 NVIDIA를 사용하는 내부 개발·평가 단계이며 Production AI는 비활성 상태다. 대화 기억·인터넷 도구·사람 확인 뒤 재개는 후속 범위다.
DB는 `/ready`에서 TLS 연결 후 읽기 전용 `SELECT 1`로 연결 상태만 확인한다.

## 구조

```text
apps/web/                    React · Vite · TypeScript (npm workspace)
  src/config/                브라우저 공개 설정 검증
  src/api/                   HTTP 클라이언트
apps/api/                    Python · FastAPI (독립 uv 프로젝트)
  src/law_rag_api/            설정과 ASGI 진입점
  tests/                     설정·Preview 격리·CORS·상태 응답 검증
reference/                   설계 참고 자료
delete/                      사용자가 보관한 이전 자료; 수정·복원하지 않음
```

현재 실행 흐름과 미구현 범위는 루트 [ARCHITECTURE_V2.md](ARCHITECTURE_V2.md)에 기록한다.
각 앱은 별도 Vercel 프로젝트이며 웹 출력은 `apps/web/dist`다.
API의 로컬 실행 모듈은 `law_rag_api.main:app`, Vercel 파일 탐색용 진입점은 `src.law_rag_api.main:app`이다.

## 설치와 로컬 실행

Node.js 24 LTS와 npm 11 이상, [uv](https://docs.astral.sh/uv/getting-started/installation/)가 필요하다.
Python 3.12는 uv가 프로젝트의 `.python-version`에 맞춰 준비한다.

```bash
npm ci
uv sync --directory apps/api --locked
```

환경 파일이 없을 때만 다음 예시를 복사한다. 기존 파일과 키를 덮어쓰지 않는다.

```bash
cp -n apps/web/.env.example apps/web/.env.local
cp -n apps/api/.env.example apps/api/.env.local
```

두 터미널에서 각각 실행한다.

```bash
npm run dev:api
npm run dev:web
```

웹 `http://localhost:5173`, API `http://localhost:8000/health`, API 명세 `/docs`.
웹의 연결 확인 버튼은 `/health`와 `/ready`를 호출한다. DB 설정이 없으면 API 연결과 DB 미준비를 구분해 안내한다.
`/health`는 DB·모델 없이 동작하고, `/ready`는 DB 연결 성공 시 200, 미설정·연결 실패 시 503을 반환한다.
DB 검사에는 연결 제한 시간을 적용하며 테이블 생성·변경·데이터 쓰기·모델 호출은 하지 않는다.

## 환경변수

| 위치 | 설정                                                 | 규칙                                                                                                      |
| ---- | ---------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| 웹   | `VITE_API_BASE_URL`                                  | 브라우저에 포함되는 API 주소. 빌드 시 확정되므로 변경 후 다시 빌드                                        |
| 웹   | `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY` | 선택 설정. 함께 지정하며 publishable 또는 legacy anon 키만 허용                                           |
| API  | `ENVIRONMENT`, `AI_MODE`, `ERROR_LOG_MODE`           | 기본값 development·disabled·redacted. 수동 임베딩에는 live 모드 필요                                      |
| API  | `WEB_ORIGIN`                                         | 허용할 웹 origin. 여러 개는 쉼표로 구분. 와일드카드·경로·인증정보 금지                                    |
| API  | `DATABASE_URL`, `NVIDIA_API_KEY`, `LAW_API_OC`       | 서버 전용. 수집에는 법령 인증값, 임베딩에는 NVIDIA 키 사용. 웹의 `VITE_*`로 복사 금지                     |
| API  | `NVIDIA_EMBEDDING_MODEL`, `NVIDIA_GENERATION_MODEL`  | Nemotron 3.5 Embed 8B·Nemotron 3 Ultra 550B. 임베딩4096차원 고정·생성1회 상한, 같은 제공자 호출 제한 공유 |

`.env.local`과 `.vercel/`은 Git에서 제외한다. API는 앱 경로의 `.env.local`을 읽고 프로세스 환경변수가 우선한다.
Preview는 `VERCEL_ENV=preview`일 때 실모델 모드와 DB·모델·법령 인증값을 거부한다. Supabase 공개 설정만 있어도 DB에 접근하지 않는다.
모든 설정값·오류 원문을 출력하지 않는다. 로컬 API 실행 명령은 요청 URL이 남는 access log도 끈다.

Development 환경을 다시 내려받을 때는 기존 로컬 설정을 먼저 확인한다. 다음 명령은 파일을 덮어쓰며,
Vercel에 없는 로컬 기본값은 각 `.env.example`을 참고해 보완해야 한다.

```bash
vercel env pull .env.local --environment=development --cwd apps/web
vercel env pull .env.local --environment=development --cwd apps/api
```

Production·Preview 파일을 로컬 개발에 사용하지 않는다. 첫 Preview 배포 후 해당 웹 origin을 API의
`WEB_ORIGIN`에 지정하고, 웹의 `VITE_API_BASE_URL`을 해당 API로 맞춰 실제 CORS 연결을 확인한다.
GitHub main 푸시로 기존 두 Vercel 프로젝트가 자동 배포된다. DB migration·데이터 초기화는 배포 과정에서 실행하지 않는다.

## 검증

```bash
npm run check
npm run format:check
```

웹은 lint·strict typecheck·설정/HTTP 테스트·프로덕션 빌드, API는 Ruff·mypy·pytest를 실행한다.
기본 화면 검증은 `npx playwright install chromium --only-shell`로 브라우저를 준비한 후
`npm run test:screen --workspace @law-rag/web`으로 실행한다. 테스트가4173번 로컬 Vite를 시작·정리하며
API 응답 예시는 테스트에만 사용한다. 같은 프로젝트의 개발 서버가 실행 중이면 먼저 종료한다.
화면 검사에서 trace·스크린샷·영상은 기본 저장하지 않는다.
`package-lock.json`과 `apps/api/uv.lock`으로 설치 버전을 고정한다. 생성물·키는 커밋하지 않는다.

## 고정 평가 실행

평가 기준은 [Linear 문서](https://linear.app/zigu2357/document/89cd6e310926), 실행 설정은
[quality-policy.json](apps/api/evaluation/quality-policy.json)이다. 질문·rubric·정책을 읽고 ID·hash·우선순위를 확인한다.
먼저 DB·모델 호출 없는 계획 검사를 실행할 수 있다.

```bash
uv run --directory apps/api python -m law_rag_api.evaluate --dry-run
```

실행에는 격리된 개발 `DATABASE_URL`, `AI_MODE=live`, 기존 NVIDIA 키가 필요하다.
운영/Preview는 거부하며 원격 개발 DB는 `--allow-remote`를 명시해야 한다. 평가가 수집·인덱싱·migration을 대신하지 않는다.

```bash
uv run --directory apps/api python -m law_rag_api.evaluate --mode retrieval --case S01
uv run --directory apps/api python -m law_rag_api.evaluate --mode answer --case S01
```

`--case`를 생략하면 고정22건 전체를 대상으로 한다. 부분 실행의 나머지 사례는 성공으로 집계하지 않는다.
`--now`는 timezone이 있는 재실행 기준 시각이며 원래 요청의 날짜·용도·지역을 채우지 않는다.
검색 모드는 query 임베딩1회, 답변 모드는 기존 질문 실행의 최대2회와40RPM/시간/취소 경계를 재사용한다.
답변 사례 사이에는 질문 시작 제한에 맞춰 대기하며 제공자 접근/공유 한도 실패를 다른 사례로 재시도하지 않는다.

결과는 기본적으로 저장소 밖의 새 임시 폴더(0700), 개별 JSON 파일(0600)에만 기록한다.
`--output`도 저장소 밖의 새 폴더여야 하며 기존 자료를 덮지 않는다. `run.json`은 입력/코드/모델/프롬프트/코퍼스
식별자와 계획·선택·기록된 사례를 담고, 사례 파일은 최종 결과 또는 검색 근거와 실패/단계/사용량을 담는다.
키·DB URL·원문 전문·중간 추론은 기록하지 않는다. 로컬 응답·인용 파일을 Git/Linear에 그대로 올리지 않는다.
실행 완료/종료코드0은 의미 정확성 통과가 아니며 `quality_acceptance`는 `unreviewed`로 남는다.
자동 구조 집계와 명시적인 의미 검토를 분리해 출력한다. 실제 질문 해결·법률 의미의 검토 없이 통과로 처리하지 않는다.

```bash
uv run --directory apps/api python -m law_rag_api.report_evaluation "$EVALUATION_DIR" --review-template
uv run --directory apps/api python -m law_rag_api.report_evaluation "$EVALUATION_DIR" --reviews "$EVALUATION_DIR/reviews.json"
uv run --directory apps/api python -m law_rag_api.report_evaluation "$EVALUATION_DIR" --compare "$PREVIOUS_EVALUATION_DIR"
```

위 변수에는 실행기가 출력한 저장소 밖 폴더를 지정한다. 집계 명령은 DB·모델을 호출하지 않는다.
`summary.json`은 고정 사례별 실행/구조/의미 상태와 건수·측정치를 담고 응답·인용문·검토 메모는 제외한다.
빈 분모·미확인 토큰·단가는 null이며 제공자 생성 토큰과 미확인 임베딩 토큰을 섞지 않는다.
후보 근거 대응·gold recall의 실제 측정과 전체 의미 검토는 별도 기준선/내용 검토 작업이다.

`--review-template`는 실제 기록된 사례에 대해 모두 미검토인 `reviews.json`을 새로 만들며 기존 검토를 덮지 않는다.
검토는 실행 설정과 사례 파일의 hash·입력 버전에 묶는다. 검토자 종류/시각·판정 이유·주장/적용/쉬운 설명과
G01~G06·실제 인용 ID를 명시해야 하며 전문가 검토를 받았다고 추정하지 않는다. 단순 인용 valid나 상태 일치는 의미 pass가 아니다.
부분 실행·실패·미검토를 숨기지 않고, G 위반은 다른 점수로 상쇄하지 않는다.
비교는 같은 입력/정책·모드·한국 기준일을 확인하고 설정 변경과 사례별 실패/검토 차이를 표시한다.
변경 효과를 통제한 실험이라고 자동 주장하지 않으며 의미 검토까지 비교하려면 `--previous-reviews`도 명시한다.

## 공식 참고

- [React + Vite 시작](https://react.dev/learn/build-a-react-app-from-scratch)
- [Vite 환경변수와 모드](https://vite.dev/guide/env-and-mode)
- [TypeScript](https://www.typescriptlang.org/docs/handbook/2/everyday-types.html)
- [Python 가상환경](https://docs.python.org/3.12/tutorial/venv.html), [uv 프로젝트](https://docs.astral.sh/uv/guides/projects/)
- [FastAPI 설정](https://fastapi.tiangolo.com/advanced/settings/), [Vercel FastAPI](https://vercel.com/docs/frameworks/backend/fastapi)

## 법령 저장 스키마

API 시작·Git 배포는 DB migration을 실행하지 않는다. `DATABASE_URL`이 가리키는 DB를 확인한 뒤 명시적으로 실행한다.

```bash
uv run --directory apps/api alembic upgrade head
uv run --directory apps/api alembic check
uv run --directory apps/api alembic upgrade head --sql
```

`ENVIRONMENT=production`에서는 `alembic -x allow_production=true upgrade head`처럼 명시해야 실행된다.
개발·검증을 마친 migration만 운영에 적용한다. `downgrade`는 데이터를 제거할 수 있으므로 격리된 테스트 DB에서만 왕복 검증한다.
DB URL·비밀번호는 명령 인자나 저장소에 쓰지 않고 API 환경 파일·프로세스 환경으로 전달한다.

PostgreSQL 통합 검사는 별도 `TEST_DATABASE_URL` 환경변수가 있을 때 실행한다. 이 값은 TLS 연결 가능한 localhost의 `law_rag_test` DB여야 하며 운영 URL은 거부한다.
이 테스트 DB에서 앱 migration이 관리하는 테이블은 모듈별로 초기화하므로 개발 코퍼스와 분리한다. PostgreSQL에 pgvector 확장 설치 파일이 필요하다. 미설정 시 해당 테스트는 skip되고 나머지 API 검사는 실행된다. 법령 원문·버전·스냅샷은 private `legal` 스키마, 벡터 청크와 계정 호출 제한은 private `retrieval` 스키마에 저장하며 브라우저 공개 키로 읽을 수 없다.

검색 테이블은 명시적인 Alembic migration이 관리하며 앱 시작이나 PGVectorStore 연결 시 생성·변경하지 않는다. `legal` 모델 자동 생성 범위에 벡터 테이블을 섞지 않는다. 초기 벡터 규격은 Nemotron Embed 8B 원형 4096차원이며 ANN 인덱스 없이 정확 검색한다. 원문 저장과 벡터 저장의 완료 상태는 별개이며 벡터 일부가 저장됐다는 이유로 법령을 검색 공개하지 않는다.

## 공식 법령 수동 수집

`DATABASE_URL` 대상 DB에 migration을 적용하고 `LAW_API_OC`를 설정한 뒤 범위를 지정한다. 앱 시작·배포에서는 실행되지 않는다.

```bash
uv run --directory apps/api python -m law_rag_api.ingest --query "신에너지 및 재생에너지" --max-items 3 --max-pages 2
```

기본 검색 범위는 신에너지 및 재생에너지법·시행령·시행규칙(`000299`, `003325`, `009474`), 전기사업법·시행령·시행규칙(`001854`, `004692`, `008038`), 건축법 시행령(`002118`), 전기안전관리법(`013718`) 총8종이다. 추가3종은 같은 수집 명령의 `--query "전기사업법" --max-items 3 --max-pages 2`로 조회한다. 수집 후 각각 명시적으로 인덱싱·전체 검증·공개해야 하며, 추가 두 법령은 각각 `--query "건축법 시행령"`, `--query "전기안전관리법"`으로 조회하고 공식 ID를 대조한다. 기본 검색은8종 중 일부만 준비되면 모델 호출 없이 자료 미준비로 끝난다. 개별 출처 조회는 이미 발행된 해당 인용을 검증하므로 다른 법령 추가 준비와 구분한다. 현행 수집으로 과거 적용 기간을 추정하지 않는다.

원격 DB 또는 Production 수집은 대상 확인 후 `--allow-remote`를 명시한다. `--history`는 연혁 목록을 사용하며 본문은 목록의 MST·시행일로 고정한다.
기본 예산은 항목 100개·목록 20페이지·검증 원문 64MiB·다음 항목 시작 검사 300초다. 시간 검사는 진행 중인 요청을 강제로 끊지 않는다.
표준 출력에는 실행 ID·상태·건수만 나온다. 부분 실패도 종료 코드 1이며, 실패 이력과 기존 원문은 보존된다. 새 원문이 수집되었다고 검색·답변 기능이 활성화되지는 않는다.

실패 항목만 재시도하려면 출력받은 실행 UUID를 지정한다.

```bash
uv run --directory apps/api python -m law_rag_api.ingest --retry-run <실행-UUID>
```

이전 실패는 보존되고 새 실행으로 연결된다. 같은 UUID의 중복 재시도는 기존 자식 결과를 반환하며, 다음 시도는 실패한 자식 UUID로 요청한다.
재시도는 최대 3회이며 현재 명령의 예산을 적용한다. `Retry-After`를 지키고 대기 시간이 30초를 넘거나 시간 예산이 부족하면 새 실행 없이 거부한다.
Ctrl+C는 가능한 범위에서 이력을 종료한다. 프로세스가 갑자기 끝난 실행은 기록한 진행 기한 이후에만 회수한다. 기존 기한 미확인 실행은 자동으로 만료 판정하지 않는다.

## 행정규칙·기관 자료 수동 저장

migration0009 적용 후 개발 DB에 명시적으로 한 자료씩 저장한다. 앱 시작·배포·질문 요청에서는 실행하지 않는다.

```bash
uv run --directory apps/api python -m law_rag_api.store_reference --kind administrative_rule --rule-id 33702 --version-id 2100000274034
uv run --directory apps/api python -m law_rag_api.store_reference --kind housing_faq --page 1
uv run --directory apps/api python -m law_rag_api.store_reference --kind housing_notice
```

`DATABASE_URL`은 API 환경 파일·프로세스 환경으로 전달한다. 행정규칙만 `LAW_API_OC`가 필요하며 모델 키는 사용하지 않는다. 원격/Production DB는 기존 수집과 마찬가지로 별도 `--allow-remote` 확인을 요구한다. 운영 migration은 자동 실행되지 않는다.

기존 국가 법령은 원래 테이블에 보존하며 새 자료는 private `legal.reference_sources`, `reference_snapshots`, `reference_observations`에 저장한다. 유형별 키·공식 버전/raw hash·원문·정확한 위치·날짜/모집 상태·첨부 미검토를 보존한다. 같은 원문 재조회는 snapshot을 재사용하고 조회시각 관측을 추가하며, 같은 시각의 중복 실행은 관측도 재사용한다. snapshot·관측은 덮어쓰기/삭제할 수 없다. HTTP가 끝난 뒤 DB 트랜잭션을 열고 SQL10초·잠금 대기5초로 제한한다. 중간 실패는 전체 rollback한다.

이 명령은 저장만 수행한다. FAQ의 다른 페이지나 첨부를 자동으로 다운로드하지 않으며, 새 자료를 검색·답변 근거로 공개하지 않는다. 이후 청크·색인·원자적 공개·출처 검증 연결은 별도 단계다.

## 이종 정본의 수동 색인

migration0010 적용 뒤 위 저장 명령의 snapshot UUID를 사용한다. 같은 NVIDIA 설정·배치8·최대40호출/300초·동일 DB40RPM 경계를 재사용한다.

```bash
AI_MODE=live uv run --directory apps/api python -m law_rag_api.index_reference --snapshot <저장된-snapshot-UUID>
```

원격/Production 대상은 별도 `--allow-remote` 확인이 필요하다. 기본 법령 벡터와 분리된 private `retrieval.reference_chunks`에 적재하고 전체 정본/청크/metadata/최신 관측 검증 뒤 `published_references`를 원자적으로 전환한다. 부분 적재·실패는 이전 완료 목록을 유지한다. 같은 source의 수집·공개는 짧은 DB 잠금을 공유하고 모델 요청 중에는 그 잠금을 잡지 않는다.

보고되는 `index_ready`는 지원하는 원문 청크의 자료 가용성이다. 법률 현재성·개인 자격 승인이나 질문 검색/인용 연결 완료를 뜻하지 않는다. 기관 자료에 가짜 조문을 붙이지 않으며, 표제·이미지·표·미확보 첨부/날짜·종료 상태를 구분한다. 새 명령은 저장된 동일 벡터를 재사용하고 기존 버전·벡터를 삭제하지 않는다.

## 수동 임베딩과 검색 대상 전환

수집 이력의 성공 항목에서 대상 `snapshot_id`를 확인한다. API 시작·배포는 이 명령을 실행하지 않는다.

```sql
SELECT snapshot_id FROM legal.ingestion_items
WHERE run_id = '<수집-실행-UUID>' AND status = 'succeeded';
```

```bash
AI_MODE=live uv run --directory apps/api python -m law_rag_api.index_snapshot --snapshot <스냅샷-UUID>
```

NVIDIA는 내부 개발·평가용이다. 키는 API 환경 파일에 두며 명령 인자로 전달하지 않는다. 원격 DB 또는 Production 대상은 별도 `--allow-remote` 확인이 필요하다. 명령이 AI 모드를 자동으로 켜지 않는다.

기본 배치는8개·모델 호출40회·전체300초다. 같은 DB에서 NVIDIA 호출 슬롯을1.5초 간격으로 공유하며429 cooldown을 지킨다. 원형4096차원·query/passage·truncate=NONE을 사용한다. 입력·키·vector·외부 오류 원문은 출력하지 않는다.

내장 이미지가 있는 단위는 원문·위치를 보존하고 검색 청크에서 제외한다. 현재 청크 규격은 `law-units-v3`다. 이미지와 `조문여부=전문`인 장·절 표제를 검색 근거에서 제외하고 원문·제외 위치를 보존한다. 이전 v1/v2 청크는 삭제하지 않지만 현재 검색에 사용하지 않으며, 명시적으로 v3 재인덱싱·전체 검증·원자적 공개 전환을 해야 한다. 준비 전 질의는 모델 호출 없이 자료 미준비로 끝난다.

이미 저장된 청크는 새 프로세스에서도 재사용한다. 아직 DB에 저장하지 못한 vector·실패 시도 수는 메모리 보고서에만 있으므로 새 명령의 영속 실행 이력으로 간주하지 않는다. 같은 ID에 다른 자료를 덮어쓰거나 기존 원문·vector를 삭제하지 않는다.

모든 청크·출처·최신 성공 수집 확인이 일치해야만 manifest와 `ready`를 한 트랜잭션으로 반영한다. 검색 경계는 비공개 `retrieval.published_chunks` view다. 부분 적재는 여기에 나타나지 않고 갱신 실패 시 이전 완료 snapshot을 유지한다. 이는 자료 적재 준비 상태이며 질문의 기준일·관할·법률적 적용 가능성은 후속 검색 정책에서 검증한다.

Project 2의 고정 모델·SDK 도구 호출 호환성은 내부 개발 환경에서만 수동 검사한다.
기존 개발 DB의 공유 `ProviderBudget`을 사용하며 설정·마이그레이션을 자동 변경하지 않는다.
기존 자격정보와 명시적 `AI_MODE=live`·공유 개발 `DATABASE_URL`이 준비된 경우 실행한다.

```sh
uv run --directory apps/api python -m law_rag_api.nvidia_tool_probe --live
```

최대 모델3회·각256토큰·전체120초·SDK 요청100초이며 실제 검색 도구는 실행하지 않는다.
한국어 인자·도구 schema·호출ID/합성 결과 대응·도구 없는 응답을 검사하고 고정 결과만 출력한다.
예산 DB 접근 실패·429·취소·잘못된 응답에서 멈추며 자동 재시도나 모델 교체는 없다.
기존 법률 답변의 요청 기본값은 바꾸지 않는다. 법률 의미 정확성과 실제 도구 실행 품질은 별도 평가한다.
