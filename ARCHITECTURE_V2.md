# Architecture V2 — law-rag-web

현재 코드의 구조와 실행 로직을 설명하는 정본이다. 구조·로직을 변경할 때 관련 그림과 근거 파일을 같은 변경에서 갱신한다.
확인일: 2026-12-02 KST. 코드 기준: 현재 작업 트리. 최근 확인한 READY Production 커밋: API `bce1a8c`, 웹 `2535f57`. 이후 변경의 실제 배포는 Vercel 무료 배포 한도로 대기한다.

실선은 구현된 연결이다. 미구현 기능은 7절에 별도로 기록하고, Project 2의 신규 구현은 뒤쪽 관련 절에 구분한다.
비밀값·접속 비밀번호·개인 사건자료는 이 문서에 기록하지 않는다.

## 1. 실행 구조와 책임

```mermaid
flowchart LR
    User["일반 사용자"] --> Web["React App / Vercel 정적 웹"]
    Web --> Query["개발 모드만 ConnectionPanel / TanStack Query 수동 연결 확인"]
    Query --> Health["GET /health / API 생존 확인"]
    Health --> Ready["성공 후 GET /ready / DB 준비 상태"]
    Ready --> Factory["create_app에서 구성한 DB 검사 함수"]
    Factory --> DBCheck["SQLAlchemy / psycopg / TLS / 읽기 전용"]
    DBCheck --> DB[("PostgreSQL / 설정한 DATABASE_URL")]
    DBCheck --> Result["성공 또는 사용 불가"]
    Result --> ReadyResponse["200 ready 또는 503 unavailable"]
    ReadyResponse --> Query
    Query --> View["전체 연결 성공 / API만 성공 / 요청 실패"]
    View --> User
    Web --> Page["QuestionPage / useQuestion / 입력·진행·최종 답변 상태 분리"]
    Page --> QuestionUI["QuestionForm / 검증·입력 보존·중복 제출 방지"]
    QuestionUI --> SSEClient["streamQuestion / POST1회·자동 재연결 없음 / 300초·2MiB / 이벤트 계약·ID·순서 검사"]
    SSEClient --> StreamAPI["POST /questions/stream / native SSE"]
    StreamAPI --> Run
    SSEClient --> AnswerUI["useQuestion 요청별 controller·늦은 응답 차단 / 검증된 최종 답변·질문 원문만 보관 / 실패·취소 시 이전 결과 유지"]
    AnswerUI --> View
    View --> CitationButton["인용 선택 / SourceSelection의 근거·as_of 고정"]
    CitationButton --> SourceUI["SourceDialog / native modal·Tab·Escape / TanStack Query / 원문20초 GET"]
    SourceUI --> GetSource
    SourceUI --> View
    Style["index.css / 공통 색·간격·서체·버튼·입력·44px 조작 / 480px 재배치·긴 문자열 줄바꿈"] --> View
    Skip["첫 Tab 본문 이동 링크 / main focus / native focus-visible"] --> View
    APIClient["JSON HTTP 클라이언트 / 웹은 SSE 경로 사용"] --> Post["POST /questions / 입력·서버 UUID"]
    Post --> Mode{"AI_MODE live"}
    Mode -->|아니요| Disabled["503 ai_disabled / 외부 연결 없음"]
    Disabled --> APIClient
    Mode -->|예| Run["run_question / LangGraph·실행 한도·단일 종료"]
    Run --> Legal["검색·보관 원문 인용·정책 검사"]
    Legal --> DB
    Run --> NIM["NVIDIA / query 임베딩1회·Ultra 생성1회 / 공유 NVIDIA_RPM 기본40"]
    Legal --> Terminal["검증된 Completed 또는 고정 Failed·Cancelled / no-store"]
    Terminal --> APIClient
    APIClient --> GetSource["GET /sources/e:UUID / 명시 as_of"]
    GetSource --> Source["published exact ID·snapshot·원문 재검사 / 모델 호출 없음"]
    Source --> DB
    Source --> APIClient
```

| 경계            | 실제 책임                                           | 근거                                                                                                                                |
| --------------- | --------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| React 진입점    | StrictMode와 단일 QueryClientProvider 구성          | [main.tsx](apps/web/src/main.tsx)                                                                                                   |
| 화면            | App shell과 연결 버튼·조회 상태 책임 분리             | [App.tsx](apps/web/src/App.tsx), [ConnectionPanel.tsx](apps/web/src/components/ConnectionPanel.tsx)                                                                                                     |
| HTTP 클라이언트 | API 주소에 요청, 시간 초과·취소 신호·응답 계약 검사 | [health.ts](apps/web/src/api/health.ts), [http.ts](apps/web/src/api/http.ts) |
| 웹 설정         | 빌드 시와 브라우저 시작 시 공개 설정 형식 검사      | [env.ts](apps/web/src/config/env.ts), [public-env.ts](apps/web/src/config/public-env.ts), [vite.config.ts](apps/web/vite.config.ts) |
| FastAPI 진입점  | 설정·CORS·상태/질문/출처 라우트 구성           | [main.py](apps/api/src/law_rag_api/main.py)                                                                                         |
| 서버 설정       | 앱별 dotenv·프로세스 환경·비밀값 타입·Preview 격리  | [settings.py](apps/api/src/law_rag_api/settings.py)                                                                                 |
| DB 검사         | PostgreSQL URL 처리·TLS·읽기 전용 SELECT·정리       | [database.py](apps/api/src/law_rag_api/database.py)                                                                                 |

브라우저는 DB에 직접 접속하지 않는다. Supabase 공개 설정은 형식만 검증하며 Supabase SDK 호출은 없다.
질문·출처 엔드포인트는 구현했다. 웹의 질문·SSE 진행·취소·최종 결과 표시는 연결했다. 로그인과 질문 흐름의 지속 대화 연결은 없다. 익명 소유권·대화 조회·기억 계약은 뒤 Project 2 절에 구분한다. 서버의 질문 빈도·동시 실행·본문 제한은 구현했다. `/ready` 성공은 DB 접속 확인이며 코퍼스·AI 답변 준비 완료를 뜻하지 않는다.

## 2. 설정 로드와 초기화

```mermaid
flowchart TD
    Start["웹 빌드 또는 앱 시작"] --> Side{"웹 / API"}
    Side -->|웹| BuildEnv["Vite loadEnv와 프로세스 환경 병합"]
    BuildEnv --> BuildCheck["parsePublicEnv 형식 검사"]
    BuildCheck -->|실패| BuildFail["빌드 실패 / 설정값을 오류에 출력하지 않음"]
    BuildCheck -->|성공| Bundle["VITE 공개 설정을 빌드에 반영"]
    Bundle --> BrowserCheck["브라우저가 공개 설정 세 필드를 다시 검사"]
    BrowserCheck -->|실패| WebFail["초기화 예외 / 전용 복구 화면 미구현"]
    BrowserCheck -->|성공| WebReady["QueryClient와 연결 확인 화면 구성"]
    Side -->|API| Import["모듈 import 시 app = create_app 실행"]
    Import --> Settings["주입한 Settings 또는 캐시된 get_settings"]
    Settings --> Load["앱 경로 .env.local / 프로세스 환경 우선"]
    Load --> Validate["타입과 WEB_ORIGIN 검증"]
    Validate --> Preview{"VERCEL_ENV가 preview인가"}
    Preview -->|예| Secrets{"live 모드 또는 DB·모델·법령 인증값 존재"}
    Secrets -->|예| APIFail["ValidationError / 앱 시작 거부"]
    Secrets -->|아니요| Configure["오류 경계·명시적 CORS와 라우트 구성"]
    Preview -->|아니요| Configure
    Validate -->|실패| APIFail
    Configure --> APIReady["API 준비 / 이 단계에서는 DB·모델 접속 없음"]
```

### 웹 설정의 세부 규칙

- 알려진 공개 필드: `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`.
- HTTP(S) 주소는 공백·끝 슬래시를 정리하며 인증정보·query·fragment가 있거나 주소가 잘못되면 거부한다. 경로가 있는 API base URL은 허용한다.
- API 주소가 없으면 브라우저 개발 모드에서만 `http://localhost:8000`을 사용한다. 그 외에는 연결 버튼을 비활성화한다.
- Supabase 주소와 공개 키는 둘 다 없거나 둘 다 있어야 한다. `sb_publishable_` 형식 또는 JWT payload의 `role=anon`을 허용한다. 이는 형식 검사이며 인증이나 서명 검증이 아니다.
- `VITE_*`는 브라우저 공개용이다. 서버 비밀값을 이 접두사로 만들지 않는다. TypeScript 타입 검사는 런타임 설정 검사를 대신하지 않는다.

### 서버 설정의 세부 규칙

- `.env.local`은 `settings.py` 위치에서 계산한 API 프로젝트 경로로 읽는다. 빈 값은 무시하고 알 수 없는 키는 무시한다.
- 기본값은 `ENVIRONMENT=development`, `AI_MODE=disabled`, `ERROR_LOG_MODE=redacted`, `WEB_ORIGIN=http://localhost:5173`이다.
- `WEB_ORIGIN`은 쉼표로 여러 origin을 받는다. 와일드카드·경로·인증정보·query·fragment를 거부한다.
- `DATABASE_URL`, `SUPABASE_SECRET_KEY`, `NVIDIA_API_KEY`, `LAW_API_OC`는 SecretStr로 취급하고 설정 검증 오류에 입력값을 숨긴다.
- Preview에서는 `AI_MODE=live`, `DATABASE_URL`, `SUPABASE_SECRET_KEY`, `NVIDIA_API_KEY`, `LAW_API_OC` 중 하나라도 있으면 시작을 거부한다. `ENVIRONMENT` 값과 별개로 적용한다.
- `get_settings`는 프로세스 내에서 캐시된다. `create_app(settings, database_probe)`에 설정과 검사 함수를 주입할 수 있다.
- AI 모드·모델 이름·오류 로그 모드는 현재 설정 필드다. 이 필드만으로 모델 호출이나 범용 로그 비식별화 기능이 실행되지는 않는다.

### HTTP 오류와 요청 식별

[errors.py](apps/api/src/law_rag_api/errors.py)의 순수 ASGI 오류 경계와 FastAPI handler가 API 오류 응답을 구성한다. CORS는 이 경계 바깥에서 응답에 적용된다.

```mermaid
flowchart TD
    Request["HTTP 요청"] --> ID["서버 UUID 생성 / scope.state에 저장 / 클라이언트 ID를 신뢰하지 않음"]
    ID --> App["라우트·Pydantic 검증 실행"]
    App -->|정상| Response["기존 응답"]
    App -->|RequestValidationError| Invalid["422 invalid_request / 고정 안내"]
    App -->|HTTPException| HTTP["기존 status / 404 not_found·5xx internal_error·기타 http_error"]
    App -->|그 외 Exception| Started{"응답 시작 여부"}
    Started -->|아니요| Internal["500 internal_error / 고정 안내"]
    Started -->|예| Stop["새 응답 전송 불가 / 원래 예외 내용을 숨긴 일반 오류로 스트림 중단"]
    Invalid --> Response
    HTTP --> Response
    Internal --> Response
    Response --> Header["X-Request-ID·단일 no-store / 오류 본문 UUID와 동일"]
    Header --> Cors["허용 origin의 CORS 적용"]
    Cors --> Client["응답 반환"]
```

- 오류 본문은 request_id·code·고정된 한국어 안내만 포함한다. 요청 본문·검증 오류 목록·외부 서비스 오류·예외 문자열을 응답이나 애플리케이션 로그에 기록하지 않는다. 처리된 오류는 원래 예외를 서버 로거로 다시 전달하지 않는다.
- 취소 등 BaseException은 일반 내부 오류로 삼키지 않는다. 응답 시작 뒤에는 이미 보낸 데이터를 되돌릴 수 없으며, SSE 고정 오류·취소·자원 정리는 아래 전송/연결 수명 경계에서 처리한다.
- `/ready`의 DB 불가 503은 기존 ReadinessResponse 계약을 유지한다. 모든 비정상 상태를 동일 오류로 바꾸지 않는다. CORS는 GET·POST와 Content-Type만 허용하고 X-Request-ID·Retry-After를 브라우저에 노출한다. 질문/출처의 자료 미준비·AI 비활성 등 고정 오류는 아래 라우트 계약으로 구분한다.

## 3. 연결 확인의 호출 순서와 응답 검사

```mermaid
sequenceDiagram
    actor User as 사용자
    participant UI as React App
    participant Query as TanStack Query
    participant API as FastAPI
    participant DB as PostgreSQL
    User->>UI: 연결 확인 클릭
    UI->>Query: refetch
    Note over UI,Query: 실행 중 버튼 비활성화
    Query->>API: GET /health, 제한 시간 5초
    API-->>Query: 200, status=ok
    alt HTTP 실패 또는 응답 계약 오류
        Query-->>UI: isError
    else 생존 확인 성공
        Query->>API: GET /ready, 제한 시간 8초
        API->>DB: TLS 연결, 읽기 전용 SELECT 1
        alt DB 검사 성공
            DB-->>API: 1
            API-->>Query: 200, status=ready, database=ok
            Query-->>UI: isSuccess, data=true
        else DB 설정 없음 또는 예상된 검사 실패
            API-->>Query: 503, status=unavailable, database=unavailable
            Query-->>UI: isSuccess, data=false
        else 다른 HTTP 상태 또는 응답 계약 오류
            Query-->>UI: isError
        end
    end
    UI-->>User: 성공·부분 성공·실패 안내
```

| 단계               | 검사                                                        | 실패 결과                                              |
| ------------------ | ----------------------------------------------------------- | ------------------------------------------------------ |
| `/health`          | HTTP 성공과 JSON 객체의 `status=ok`                         | 예외 → 화면의 일반 연결 오류. `/ready`를 호출하지 않음 |
| `/ready` 성공      | HTTP 성공, `status=ready`, `database=ok`                    | 조합이 다르면 응답 계약 오류                           |
| `/ready` 사용 불가 | HTTP 503, `status=unavailable`, `database=unavailable`      | 정상적인 준비 상태 결과 `false`. API 자체 실패와 구분  |
| 그 외              | 503 이외 HTTP 실패, JSON 파싱 오류, 네트워크·취소·시간 초과 | 예외 → 일반 연결 오류                                  |

요청의 AbortSignal과 단계별 시간 초과 신호를 합친다. 클라이언트 중단이 서버 SQL을 직접 취소하는 별도 프로토콜은 없다.
5초는 HTTP 생존 확인, 8초는 HTTP 준비 상태 확인의 제한이며 전체 두 단계에 공유되는 하나의 deadline은 아니다.

### 웹 HTTP 전송 경계

[http.ts](apps/web/src/api/http.ts)의 `fetchApiJson`은 현재 health·ready 조회가 공유한다.
질문 입력·실행 스트림은 아래 streamQuestion과 React 상태가 소유한다. HTTP 실패의 apiFailure 변환을 공유하고 비용이 드는 POST를 Query 자동 재시도에 넣지 않는다.

```mermaid
flowchart TD
    Query["ConnectionPanel / useQuery / AbortSignal / 고정 endpoint"] --> Request["fetchApiJson / 요청 신호+단계 timeout / credentials omit·no-store·redirect error"]
    Request -->|호출자 취소| Cancel["원래 abort reason 전파 / 자동 재요청 없음"]
    Request -->|네트워크·시간 초과| Network["고정 ApiError upstream_unavailable 또는 timeout"]
    Request --> Parse["response.json을 unknown으로 수신"]
    Parse -->|정상 또는 명시 허용503| Contract["health/ready 상태 조합 검사 / 준비 DB unavailable은 false"]
    Contract -->|성공| Result["TanStack Query 조회 데이터 / React 렌더"]
    Contract -->|불일치| Invalid["고정 응답 계약 오류 / 원문 비공개"]
    Parse -->|오류 상태| Envelope{"알려진 code·bool retryable·UUID / message 또는 failed sequence"}
    Envelope -->|유효| Metadata["허용 metadata만 ApiError로 복사 / 메시지는 로컬 고정 문구 / rate 대기 양의 안전 정수"]
    Envelope -->|유효하지 않음| Fallback["플랫폼413 입력 오류·429 요청 제한 / 그 외 invalid_response / 원문 비공개"]
    Parse -->|JSON 오류| JSONError["HTTP 오류면 고정 상태 fallback / 성공 HTTP면 invalid_response"]
    Metadata --> Error["조회 실패 / 입력·기존 자료를 변경하는 동작 없음"]
    Fallback --> Error
    JSONError --> Error
    Network --> Error
    Invalid --> Error
```

- 조회는 TanStack Query가 소유하고 UI 구성은 App/ConnectionPanel로 나눈다. 입력·진행 스트림·법률 근거를 조회 cache에 섞지 않는다. API 자동 재시도는 없다.
- [Playwright 설정](apps/web/playwright.config.ts)의 `npm run test:screen --workspace @law-rag/web`은 로컬 Vite4173을 시작·종료하고 실제 Chromium에서 화면을 검증한다. 기존 서버를 재사용하거나 운영 API에 연결하지 않는다. trace·영상·스크린샷은 기본 비활성이고 생성 결과는 gitignore다.
- [화면 검증](apps/web/tests/screen/foundation.spec.ts)의 합성 API 응답은 테스트 파일에만 있으며 배포 UI의 예시/실제 결과로 저장하지 않는다. 자동 호출 없음·본문 이동 초점·모바일 넘침·진행 중 중복 방지·정상/실패/수동 재시도를 검사한다. 서버·모델·법률 정확성 실제 검증을 이 모형 화면 검사로 대체하지 않는다.

### 화면 상태와 재시도

```mermaid
stateDiagram-v2
    [*] --> ConfigCheck
    ConfigCheck --> Disabled: API 주소 없음
    ConfigCheck --> Idle: API 주소 있음
    Idle --> Checking: 사용자가 연결 확인
    Checking --> Ready: API 정상, DB 정상
    Checking --> ApiOnly: API 정상, DB unavailable
    Checking --> Failed: HTTP·JSON·네트워크·시간 초과 오류
    Ready --> Checking: 수동 재확인
    ApiOnly --> Checking: 수동 재확인
    Failed --> Checking: 수동 재시도
```

- query key는 `['health', apiBaseUrl]`이다. 자동 실행·자동 재시도·창 초점 복귀 시 재조회는 꺼져 있다.
- 화면 우선순위는 주소 미설정 → 실행 중 → 오류 → 성공 결과 → 초기 안내다. 기존 데이터가 있어도 새 요청 중에는 진행 상태가 먼저 보인다.
- DB 사용 불가 응답은 query 오류가 아니라 성공 결과 `false`다. 화면은 API만 연결되었다고 표시한다.
- 진행 중과 주소 미설정 상태에서 버튼을 비활성화하며, 종료 뒤 수동 재확인이 가능하다.
- 상태 문구는 live region으로 알리고 버튼의 키보드 초점을 표시한다. 이 연결 진단 패널은 질문 입력·대화·요청 취소 상태를 소유하지 않는다. 질문과 취소는 QuestionPage가 담당한다.

### 질문 입력·검증·제출 경계

[QuestionForm.tsx](apps/web/src/components/QuestionForm.tsx)가 React로 원문·선택·오류·제출 상태를
관리하고 [questions.ts](apps/web/src/api/questions.ts)가 서버와 같은 요청 schema를 검사한다.
현재 App의 QuestionPage가 실제 submit callback을 전달한다. API 주소가 없는 환경만 버튼이 비활성이다.
별도의 검증용 callback은 [테스트 페이지](apps/web/tests/screen/fixtures/question.html)에만 있다.

```mermaid
flowchart TD
    Input["React QuestionFields / 질문·선택 목적·시군구·기준일·사건 날짜 / 기본 전부 빈 문자열"] --> Edit["controlled textarea/input/select / 원문 자르기·maxLength 없음 / code point 문자 수 / 수정 시 이전 오류 해제 / 진행 중 대기 시각은 보존"]
    Edit --> Optional["native details 선택 정보 / 접어도 입력 보존 / KST 오늘 기본 정책 안내"]
    Optional --> Submit["form noValidate / submit preventDefault / 제출 중 ref·callback 없음·재시도 대기면 종료"]
    Submit --> Check["validateQuestion / Zod strict / 질문·지역4000 code points / 실제 YYYY-MM-DD / enum 또는 null"]
    Check -->|실패| Error["고정 필드 오류 / 입력 유지 / 필요한 details 열기 / 다음 animation frame 첫 오류 focus"]
    Check -->|성공| Guard["submitting ref를 await 전 true / busy·readonly / 질문 원문 그대로 / 미입력 선택값만 null"]
    Guard --> Callback["주입한 onSubmit await / 폼 자체는 fetch·자동 재시도·저장소 기록 없음"]
    Callback -->|실패| Fail["ApiError 고정 문구·선택 대기 초 / 알 수 없는 오류는 고정 internal_error / 입력 보존"]
    Callback -->|완료| Success["입력·선택 유지 / callback의 결과 상태는 부모 책임"]
    Fail --> Finally["finally ref false·busy false / 대기 중에는 수정 가능·제출 비활성"]
    Success --> Finally
    App["QuestionPage / API 주소 유무"] --> Disabled["주소 없으면 callback 없음 / 작성 가능·제출 비활성 / 네트워크0회"]
```

- 날짜를 text로 받아 잘못된 날짜도 조용히 비우지 않는다. trim은 공백 여부 판단에만 사용하고 질문·유효한 지역 문구를 바꾸지 않는다. 선택값 미입력은 null이며 시점 충돌을 현재 날짜로 자동 덮어쓰지 않는다.
- 기준일 생략은 전송일의 한국 날짜 정책을 알리고 과거 사건의 발생 시점을 추가 확인한다고 표시한다. 답변 기준일은 서버가 반환한 날짜를 그대로 표시한다. 오래 열린 탭의 클라이언트 날짜로 현재 여부를 다시 판정하지 않는다.
- 동시 제출은 React 재렌더 전에 ref로 차단한다. 처리 중 입력은 readonly/select disabled이며 원문을 유지한다. 성공·실패 때 지우거나 영속 저장·로그로 내보내지 않는다. 실제 요청 취소는 후속 API 연결이 담당한다.
- [입력 검사](apps/web/tests/questions.test.ts)와 [실제 브라우저 검사](apps/web/tests/screen/questions.spec.ts)는 4000/4001 Unicode·공백 보존·미입력 사실·잘못된 날짜·중복 submit·실패/성공 입력 유지·초점을 확인한다. 테스트 callback은 명시적 완료 버튼으로만 종료되며 실제 모델이나 API를 호출하지 않는다.

### 웹 SSE·React 실행 상태

[question-stream.ts](apps/web/src/api/question-stream.ts)는 `fetch`로 POST 한 번만 실행한다.
[events.ts](apps/web/src/api/events.ts)가 metadata 진행과 최종 결과를 검사하고,
[useQuestion.ts](apps/web/src/hooks/useQuestion.ts)가 요청 수명과 마지막 검증 결과를 소유한다.
[QuestionPage.tsx](apps/web/src/components/QuestionPage.tsx)는 폼·진행·취소·이전/새 답변을 배치한다.

```mermaid
flowchart TD
    Submit["streamQuestion / QuestionRequest safeParse / timeout1~300000ms / 호출자 취소 사전 확인"] --> Fetch["owned AbortController + caller +300초 / POST questions/stream JSON / credentials omit·no-store·redirect error"]
    Fetch -->|비성공 HTTP| ErrorBody["JSON unknown 또는 고정 플랫폼 실패 / apiFailure / 다른 POST·모델로 재시도 없음"]
    Fetch -->|성공| Headers{"text/event-stream / body / 서버 X-Request-ID UUID 유효"}
    Headers -->|아니요| Invalid["고정 invalid_response / 원문 비공개"]
    Headers -->|예| Read["reader.read / 누적 byte 최대2MiB / fatal UTF8 streaming decode"]
    Read --> Parser["eventsource-parser / buffer2MiB / CR·LF·CRLF·BOM·multi-data / comments·retry hint는 추가 호출 권한 아님"]
    Parser --> Contract{"strict Event / request UUID·wire event·id 동일 / sequence1부터 연속·최대5"}
    Contract -->|불일치·진행 역행·알 수 없는 필드| Invalid
    Contract -->|progress| Phase["accepted→retrieving→generating→validating 단조 증가 / phase만 React callback / 법률 본문 없음"]
    Phase --> Read
    Contract -->|첫 유효 terminal| Terminal["completed의 Answer 계약·요청ID 일치 / Failed code·retry 정책 / Cancelled reason"]
    Terminal --> Done["첫 terminal 확정 / 이후 domain callback 무시 / 추가 read 없음"]
    Read -->|terminal 없는 EOF| Invalid
    Fetch -->|네트워크·시간 초과| Failure["upstream_unavailable 또는 timeout / caller 취소면 원래 abort 전파"]
    ErrorBody --> Close["finally owned transport abort / reader cancel·releaseLock / 자동 재연결 없음"]
    Invalid --> Close
    Failure --> Close
    Done --> Close
```

```mermaid
flowchart TD
    Form["폼의 유효 요청 / 입력은 Form React 상태"] --> Gate{"active controller 없음 / API 주소 있음"}
    Gate -->|진행 중| Ignore["추가 실행 없음"]
    Gate -->|주소 없음| Disabled["ai_disabled 실패 / API 없음"]
    Gate -->|허용| Start["고유 controller ref 설정 / run running·connecting / 이전 result 유지"]
    Start --> Client["streamQuestion / 동일 controller signal"]
    Client -->|progress| Check{"현재 active와 같은 객체 / aborted 아님"}
    Check -->|예| Progress["run phase 갱신 / 쉬운 한국어 진행 / 요청 취소 버튼"]
    Check -->|아니요| Late["이전 요청·취소 뒤 이벤트 무시"]
    Client -->|terminal| Current{"현재 controller 일치·취소되지 않음"}
    Current -->|아니요| Late
    Current -->|completed| Result["question 원문 + 검증된 Answer를 함께 교체 / run completed"]
    Current -->|failed 또는 예외| Failed["run failed / 고정 ApiError·대기 안내 / 기존 result·입력 유지"]
    Current -->|cancelled| Cancelled["run cancelled / 입력·이전 result 유지"]
    Progress --> UserCancel["취소 클릭 / active ref 먼저 null / controller abort / cancelled"]
    Start --> Unmount["unmount effect cleanup / active null 후 abort / 이후 setState 없음"]
    Result --> Finally["finally 본인 controller일 때만 active null / 폼 finally busy 해제"]
    Failed --> Finally
    Cancelled --> Finally
    UserCancel --> Finally
    Unmount --> Finally
    Result --> View["답변한 질문 명시 + AnswerView / 현재 입력과 다른 이전 답변 혼동 방지"]
```

- 첫 유효 terminal 뒤에는 상태를 다시 공개하지 않는다. 각 read의 byte/UTF8 검사를 먼저 적용하고 parser의 이후 domain 이벤트는 무시한다. 정상 SSE 종료를 기다리며 새 요청을 재실행하지 않으며, terminal 없는 EOF·절단 JSON·ID/순서 오류는 답변으로 승격하지 않는다.
- 진행·입력·마지막 질문/답변은 React가 소유한다. TanStack Query에 스트림이나 초안을 넣지 않는다. 취소는 ref를 먼저 무효화하고 transport를 닫으며, 이전 요청의 finally도 새 controller를 지우지 못한다. 브라우저 중단은 서버 RequestLifetime의 취소·자원 정리 경계로 이어지지만 NVIDIA 원격 연산/과금 중단까지 보장하는 프로토콜은 아니다.
- Production의 AI disabled와 Preview 비밀값 격리를 유지한다. API 주소 없는 Preview는 작성한 내용을 보존하며 전송 버튼이 비활성이다. 연결/DB 진단 패널은 개발 모드에만 표시한다. 키·모델명·DB 내부 용어는 실제 질문/답변 흐름에 노출하지 않는다.
- [파서 공식 소스](https://github.com/rexxars/eventsource-parser)는 작은 형식 파서로만 사용한다. 자동 재연결 기능을 가진 EventSource·추가 retry SDK·다른 모델/유료 fallback은 쓰지 않는다. [SSE 형식](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events)의 comments·UTF8·data/id를 처리한다.
- [프로토콜 검사](apps/web/tests/question-stream.test.ts)는 분할 UTF8·CRLF·multi-data·heartbeat·요청/순서/ID/단계 오류·초안/추가 필드 거부·EOF·429·timeout·취소·2MiB 상한을 확인한다. [실제 화면 검사](apps/web/tests/screen/stream.spec.ts)는 한 POST·진행/완료·실패 시 이전 결과/입력 유지·취소 후 늦은 결과 격리를 합성 응답으로 검증한다.
- 실제 Chromium에서 공개 예시 질문 한 건을 로컬 API·로컬 개발 PostgreSQL·선정 NVIDIA 모델에 연결했다. POST1회, SSE200, 약13.9초, 표시 인용3개, 입력 보존, page error0·모바일 가로 넘침0을 확인했다. 합성 데이터가 아닌 이 연동 검증도 고정 법률 평가셋의 의미 정확도 점수를 대신하지 않는다. 임시 API/웹 서버는 확인 후 종료했다.

- [접근성 화면 검사](apps/web/tests/screen/accessibility.spec.ts)는 재시도로 버튼이 사라지는 동안 닫기 초점을 유지하고 Escape로 인용 버튼에 복귀하는지 확인한다. 280×320 터치 화면에서 긴 질문·한글·URL·조문, 자료 정보 펼치기·고정 닫기, 44px 조작 영역과 가로 넘침을 확인한다.

### 실패 안내·재시도 대기와 입력 보존

```mermaid
flowchart TD
    Error["HTTP 또는 SSE Failed → 고정 ApiError / retryable·양의 retryAfterSeconds"] --> Stamp["수신 시각 receivedAtMs / retryNotBeforeMs 확정 / 원문 오류 비공개"]
    Stamp --> Clock["useRetryDelay / React state 시각·effect timer / render 부작용 없음"]
    Clock --> Tick["남은 초 올림 / 60초 이하는 1초·긴 대기는 최대60초 간격 / 만료된 cache는 0ms 보정"]
    Tick --> Wait{"남은 시간 양수"}
    Wait -->|예| Hold["FailureNotice alert는 고정 / timer aria-live off / 긴 대기는 분 표시 / 제출·재확인 비활성"]
    Hold --> Edit["질문·선택값 수정 가능 / 기존 답변·인용·cache 보존 / 수정해도 대기 우회 없음"]
    Edit --> Tick
    Wait -->|아니요| Ready["완료 status / 버튼 재활성 / 네트워크 자동 호출 없음"]
    Ready --> Manual["사용자가 질문 재제출 또는 원문 재확인 / 중복 ref·진행 중 GET 공유"]
    Clock --> Cleanup["오류 시각 변경·unmount / timer 해제"]
```

- [FailureNotice](apps/web/src/components/FailureNotice.tsx)를 질문 폼·실행 상태·원문 조회가 공유한다. [useRetryDelay](apps/web/src/hooks/useRetryDelay.ts)의 대기는 UI 안내이며 서버의 계정 예산·동시 실행 제한을 대신하지 않는다. 타이머 종료·창 초점 복귀·입력 수정으로 모델 호출을 재실행하지 않는다.
- [복구 화면 검사](apps/web/tests/screen/recovery.spec.ts)는 대기 중 수정·추가 제출 차단·만료 후 수동 실행, 원문 GET 중복 방지, 재확인 실패 시 이전 자료 보존, 날짜가 바뀐 탭의 서버 기준일 보존을 확인한다. 합성 응답이며 모델·법률 정확성 평가가 아니다.

### 최종 답변 계약과 화면

[answers.ts](apps/web/src/api/answers.ts)의 Zod schema가 응답을 검증하고 TypeScript 타입을 추론한다.
[AnswerView.tsx](apps/web/src/components/AnswerView.tsx)는 이 타입의 최종 답변 또는 null을 표시한다.
현재 QuestionPage가 검증 완료 답변을 전달하며 첫 결과 전에는 null이다. [검사용 HTML](apps/web/tests/screen/fixtures/answer.html)은 Vite 개발 서버의 테스트 진입점으로만 열고 production build에 포함하지 않는다.

```mermaid
flowchart TD
    Fixture["테스트 전용 합성 Answer / 실제 결과가 아니라는 문구 / 운영 빌드 미포함"] --> Parse["parseAnswer unknown / Zod safeParse / strictObject / schema→TS 타입 추론"]
    Parse --> Shape{"4개 status·필드·개수·문자 제한·UUID·명시 YYYY-MM-DD 유효"}
    Shape -->|불일치| Reject["고정 ApiError invalid_response / raw Zod 오류·입력 비공개"]
    Shape -->|answered| Citation{"공식 공개 URL·query 허용 / quote code points와 위치 / 날짜 범위 / unique evidence·cited IDs 전체 일치"}
    Citation -->|불일치| Reject
    Citation -->|통과| View["AnswerView / useId heading / 서버 as_of를 답변 기준일로 그대로 표시"]
    Shape -->|나머지 status| View
    App["실제 App / 첫 결과 전 answer null"] --> Empty["질문 후 결과가 표시된다는 빈 상태 / 가짜 답변 없음"]
    View --> Answered["answered / 주장 우선·plain text / 중복 인용 ID 표시 제거 / 인용 버튼에서 SourceDialog / 공식 링크는 패널의 새 탭 / 적용 한계"]
    View --> Clarify["needs_clarification / 필요한 추가 사실·시점 질문 목록"]
    View --> Abstain["insufficient_evidence / not_found·conflicting_sources·unsupported_date 별도 설명 / 날짜 대체 안 함"]
    View --> Outside["out_of_scope / 지원 범위 밖 설명을 plain text로 표시"]
```

- Python과 같은 Unicode code points로 길이·인용 구간을 검사하며 원문·사용자 문구를 trim/자르지 않는다. 출처의 인증 query·임의 호스트·미해결/중복 evidence·기준일 밖 버전을 거부한다. 이 클라이언트 검증은 구조 검사이며 원문 대조·법률 의미 정확성 검증을 대신하지 않는다.
- 모델 문구는 React 텍스트로만 렌더링한다. HTML/Markdown 실행·새 모델 호출·예시 응답의 운영 전환은 없다. 설치 목적·기준일 질문과 답변 유보를 성공 법률 결론처럼 표시하지 않는다. 인용 버튼은 원문 패널을 열고, 패널의 링크는 공식 문서만 새 탭으로 열며 이를 알린다.
- [Zod 공식 문서](https://zod.dev/basics)의 schema/type 추론을 사용해 런타임 검사와 타입을 따로 복제하지 않는다. 스타일은 기존 CSS 변수·서체·focus·44px 링크 규칙을 재사용하며 긴 문장은 줄바꿈한다.
- [계약 검사](apps/web/tests/answers.test.ts)는 Unicode·출처·인용·날짜·누락/중복·알 수 없는 필드의 거부를 확인한다. [실제 화면 검사](apps/web/tests/screen/answers.spec.ts)는 빈 상태·모든 결과 상태·과거 기준일·모델 텍스트 비실행·공식 링크·모바일·키보드를 확인한다. 이 예시들을 법률 정답 평가셋으로 쓰지 않는다.

### 인용 선택·원문 조회·대화상자

[AnswerView](apps/web/src/components/AnswerView.tsx)의 인용 버튼은 해당 답변의 `Evidence/as_of`를
[SourceSelection](apps/web/src/api/sources.ts)으로 고정한다. API 주소는 QuestionPage→AnswerView→
[SourceDialog](apps/web/src/components/SourceDialog.tsx)로 명시적으로 전달하며 컴포넌트에서 전역 설정을 다시 읽지 않는다.

```mermaid
flowchart TD
    Click["인용 버튼 / 원래 trigger 요소 저장 / Evidence·as_of를 React selected에 보관"] --> Mount["SourceDialog mount / Query key source·API URL·evidence_id·as_of / native showModal"]
    Mount --> Original["선택한 quote·자료 종류·실제 제목·조문 또는 문단 label·기준일·공식 링크를 즉시 표시 / 모델 주장과 구분"]
    Original --> Kind{"자료 종류"}
    Kind -->|법령·행정규칙| Rule["실제 자료 시행일·적용 종료일 / 미확인 종료일은 미확인 표시"]
    Kind -->|공식 안내·사업 공고| Agency["게시일·항목 기준일·모집 상태 / 실제 값만 표시 / 법령 시행일·조문 만들지 않음"]
    Agency --> Limits["해당 날짜 당시의 안내 / 현재 신청 자격·접수 별도 확인 / 첨부 미확인 / 내부 namespace·raw hash 미표시"]
    Rule --> Official["종류에 맞는 공식 원문 링크 / 법령·행정규칙만 공식 버전·번호 더보기"]
    Limits --> Official
    Mount --> HasURL{"API 주소 있음"}
    HasURL -->|아니요| NoAPI["연결 준비 상태 / 추가 HTTP 없음 / 인용은 유지"]
    HasURL -->|예| Query["TanStack Query / signal 소비 / 자동 retry·focus/reconnect refetch 없음 / 공개 법률 자료만 cache"]
    Query --> Get["lookupSource / encode ID·as_of / GET sources / HTTP20초·no-store·취소 / 모델0회"]
    Get --> Parse["sourceDetailSchema strict / 날짜·UUID·hash·JSON/XML/HTML / 필드 또는 HTML 투영 좌표 / 기관 자료의 가짜 조문·시행일·현행 확인 거부"]
    Parse --> Match{"선택과 동일 as_of / ID·종류·버전·제목·URL·시행기간·게시/항목 날짜·상태·quote·조문/문단/span"}
    Match -->|아니요| Invalid["고정 invalid_response / 받은 다른 quote 비공개 / 선택 인용 유지"]
    Match -->|예| Success["검증된 SourceDetail / 인용·버전 재확인 상태 / 한국 시간 자료 확인일"]
    Get -->|404·준비 안 됨·연결·시간 초과| Failure["고정 실패 이유 / 기존 인용·공식 링크 보존 / retryable만 수동 다시 확인"]
    Query --> Cached["재조회 중/실패 시 cache의 이전 확인일은 이전 정보로 표시 / 인용 본문을 새 값으로 대체하지 않음"]
    Failure -->|대기 종료 후 사용자 수동 재확인 / 닫기 버튼 focus / cancelRefetch false로 진행 중 GET 공유| Query
    Invalid --> Failure
    Original --> Meaning["인용한 일부라고 명시 / 자료 버전 번호는 공식 법령키 / snapshot·raw hash·JSON 경로·순위는 UI에 표시하지 않음"]
```

```mermaid
flowchart TD
    Open["native dialog showModal / 배경 inert / 첫 조작은 닫기 버튼 / 재시도 버튼 제거 전 닫기로 초점 이동"] --> Tab["Tab·Shift+Tab / 현재 보이는 button·공식 link·summary 다시 조회"]
    Tab --> Boundary{"첫/마지막 또는 외부 초점"}
    Boundary -->|예| Wrap["preventDefault / 반대 끝으로 focus / 브라우저 chrome으로 이탈 방지"]
    Boundary -->|아니요| Native["기본 키보드 조작"]
    Open --> Small["폭 viewport-2rem·최대48rem / 높이100dvh-2rem / 내부 scroll / 고정 header·닫기44px"]
    Open --> Keep["부모에 새 답변이 와도 선택한 인용·날짜는 고정 / 읽는 원문을 바꾸지 않음"]
    Open --> Close["닫기 클릭 또는 native cancel Escape / preventDefault 후 selected null"]
    Close --> Unmount["Dialog unmount / Query signal abort / native close cleanup"]
    Unmount --> Server["진행 중 GET은 RequestLifetime 취소 / DB·엔진 정리 / 모델 호출 없음"]
    Unmount --> Focus{"원래 인용 버튼이 아직 연결되어 있음"}
    Focus -->|예| Return["다음 animation frame 원래 버튼 focus"]
    Focus -->|아니요| Heading["새 답변 heading tabindex -1로 focus / 이미 바뀐 페이지의 제거된 버튼에 의존하지 않음"]
```

- 클라이언트의 hash 검사는 형식 검사다. 실제 보관 raw hash·청크 manifest·원문 위치 대조는 기존 `/sources` 서버 경계가 수행한다. 응답에 다른 인용·날짜·버전·본문이나 검색 순위가 섞이면 표시하지 않는다. 외부 원문은 React 텍스트로만 표시하고 전체 조문이라고 오인시키지 않는다.
- 원문 조회는 선택한 인용의 추가 정보를 읽는다. 조회 실패나 교체된 ID가 기존 답변의 인용을 삭제하지 않는다. 새 자료/버전으로 조용히 바꾸지 않으며 공식 사이트 링크로 전체 법령을 확인할 수 있다. 확인일·법령키와 시행일로 사용한 자료를 확인하고 DB UUID/내부 형식은 사용자 흐름에 노출하지 않는다.
- query cache에는 법률 인용 정보만 들어가고 질문/실행 스트림을 넣지 않는다. 모달 종료는 조회 소비자를 취소하고 이후 결과가 모달을 다시 열지 못한다. React 개발 StrictMode는 최초 GET 취소 후 재구독할 수 있으며 실제 검증에서는 GET2회 중 완료200 한 번을 관찰했다. 질문 POST나 모델을 재실행하는 동작은 아니다.
- [네이티브 dialog](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/dialog)와 기존 [TanStack Query](https://tanstack.com/query/latest/docs/framework/react/guides/query-cancellation)를 재사용한다. 추가 대화상자 라이브러리는 없다. Native modal의 배경 inert에 더해 실제 Chromium 검사에서 발견한 Tab 이탈을 국소 keyboard 처리로 막는다.
- [출처 계약 검사](apps/web/tests/sources.test.ts)와 [화면 검사](apps/web/tests/screen/sources.spec.ts)는 근거·버전·구간·원문·날짜·위치·추가 순위 거부, 실패 시 원문 유지/수동 복구, 닫기/늦은 응답, Tab/Escape/초점 복귀와280×320 긴 원문 스크롤을 확인한다.
- 실제 공식 개발 코퍼스의 인용213 code points로 브라우저→실제 GET `/sources`→로컬 PostgreSQL/보관 원문 재검증→패널을 확인했다. 선행 답변만 명시적 합성 검사 예시로 준비했고 실제 법률 답변 생성으로 보고하지 않는다. 원문200·동일 quote/버전/링크·Escape 초점 복귀·page error0, AI disabled 및 NVIDIA 예산 무변경(추가 모델0회)을 확인했다. 임시 서버는 종료했다.

- 출처 종류의 문구·실제 위치 선택은 [sourceLabels.ts](apps/web/src/components/sourceLabels.ts)를 AnswerView/SourceDialog에서 재사용한다. 기관 자료에 조문·시행일을 만들지 않으며 게시일·항목 기준일과 조회 확인일을 구분한다. 종료 공고는 종료·첨부 내용 미확인으로 표시하며 현재 답변 근거의 승인은 API/답변 계약에서 거부한다.
- 새 종류의 계약 검사는 [reference-sources.test.ts](apps/web/tests/reference-sources.test.ts), 실제 Chromium 표시는 [reference-sources.spec.ts](apps/web/tests/screen/reference-sources.spec.ts)가 담당한다. 합성 자료로 종류별 날짜·공식 링크·종료 공고·일치하지 않는 응답 거부·인용 보존과 수동 복구·280×320 긴 한글/원문·터치·Tab/Escape·초점 복귀를 검사했다. 기존 화면을 재사용하며 새 상태 관리·라이브러리·스타일 체계를 추가하지 않았다.

## 4. FastAPI 경계와 DB 검사

`/health`는 비동기 핸들러이며 외부 연결 없이 `{"status":"ok"}`를 반환한다.
`/ready`는 동기 핸들러로, 기본 검사 함수 또는 주입한 함수를 호출한다. 준비되면 200, 사용 불가면 503이다.
FastAPI 기본 명세·문서 경로 `/openapi.json`, `/docs`, `/redoc`도 제공한다. 등록하지 않은 경로는 404다.

CORS는 허용 origin을 명시하고 credentials를 허용하지 않는다. 허용 method는 GET·POST, 추가 허용 header는 Content-Type이다. X-Request-ID·Retry-After를 expose한다.
허용하지 않는 origin/method의 preflight는 400이다. 실제 요청에서 CORS는 브라우저의 응답 읽기를 제어하며 인증·호출 제한을 대신하지 않는다.

```mermaid
flowchart TD
    Request["readiness에서 DB 검사 호출"] --> Configured{"DATABASE_URL 존재"}
    Configured -->|아니요| Unavailable["false 반환"]
    Configured -->|예| Parse["URL 파싱"]
    Parse --> Driver{"postgres / postgresql / postgresql+psycopg"}
    Driver -->|아니요| Unavailable
    Driver -->|예| TLS["psycopg로 정규화 / require 이상 TLS 유지"]
    TLS --> Engine["Engine 생성 / NullPool / 연결 제한 5초 / prepare 비활성"]
    Engine --> Connect["연결 후 postgresql_readonly=True"]
    Connect --> Select["SELECT 1"]
    Select --> Compare{"반환값이 1인가"}
    Compare -->|예| True["true 반환"]
    Compare -->|아니요| Unavailable
    Parse -->|SQLAlchemyError 또는 ValueError| Unavailable
    Engine -->|SQLAlchemyError 또는 ValueError| Unavailable
    Connect -->|SQLAlchemyError 또는 ValueError| Unavailable
    Select -->|SQLAlchemyError 또는 ValueError| Unavailable
    True --> Cleanup["컨텍스트 종료 / 생성한 Engine dispose"]
    Unavailable --> Cleanup
    Cleanup --> Return["readiness가 결과를 HTTP 상태로 변환"]
```

- DB URL이 없거나 PostgreSQL 계열 드라이버가 아니면 접속하지 않는다. 드라이버는 `postgresql+psycopg`로 맞춘다.
- `sslmode=require`, `verify-ca`, `verify-full`은 유지하고 그 외 값은 `require`로 바꾼다.
- `connect_timeout=5`는 접속 단계의 제한이다. SQL 실행 전체에 대한 별도 statement timeout은 아직 없다.
- `prepare_threshold=None`으로 서버 prepared statement 자동 생성을 끄고 NullPool을 사용한다.
- `SELECT 1`의 비교 결과를 bool로 반환한다. 테이블 조회·생성·migration·데이터 쓰기는 하지 않는다.
- 예상된 파싱·SQLAlchemy 오류는 상세 메시지를 기록하지 않고 `false`로 바꾼다. 비밀번호·DSN을 응답에 포함하지 않는다.
- 생성한 Engine은 성공·실패 모두 finally에서 dispose한다. 생성 전 실패에는 해제할 Engine이 없다. 명시적으로 잡지 않은 예외는 전파되고, Engine이 있으면 동일하게 정리한다.

## 5. Git 기반 자동 배포와 환경 경계

```mermaid
flowchart TD
    Git["GitHub yjs000/law-rag / main 푸시"] --> Integration["Vercel Git 연동 / 해당 커밋으로 배포 생성"]
    Integration --> WebBuild["law-rag-web / apps/web / Node 24 / npm 잠금 파일"]
    Integration --> APIBuild["law-rag-api / apps/api / Python 3.12 / uv 잠금 파일"]
    WebBuild --> ViteBuild["npm run build / strict TS 검사 후 Vite / dist"]
    APIBuild --> Entrypoint["src.law_rag_api.main:app 파일 탐색 및 의존성 구성"]
    ViteBuild --> WebSuccess{"빌드 성공"}
    Entrypoint --> APISuccess{"빌드 성공"}
    WebSuccess -->|예| CDN["Production 웹 주소 / VITE 공개 설정"]
    APISuccess -->|예| Function["Production FastAPI / 서울 icn1 / 서버 환경"]
    WebSuccess -->|아니요| FailedBuild["배포 실패 / 로그 확인 후 수정 커밋"]
    APISuccess -->|아니요| FailedBuild
    CDN --> Browser["브라우저에서 연결 확인"]
    Browser --> Function
    Function --> DB[("기존 DATABASE_URL로 DB 읽기 전용 검사")]
```

| 설정            | 적용 범위와 현재 연결                                                                |
| --------------- | ------------------------------------------------------------------------------------ |
| 웹 주소         | `https://law-rag-web.vercel.app`                                                     |
| API 주소        | `https://law-rag-api-opal.vercel.app`                                                |
| 로컬 API 모듈   | `law_rag_api.main:app`; uv가 설치한 패키지 경로 사용                                 |
| Vercel API 모듈 | `src.law_rag_api.main:app`; 실제 파일 위치로 탐색. 패키지 내부는 상대 import         |
| 브라우저 설정   | Vite 빌드 시 확정. 변경하면 다시 빌드해야 함                                         |
| 서버 설정       | API 환경에서 읽음. 키·DB URL을 브라우저에 전달하지 않음                              |
| Preview         | 별도 환경. 운영 DB·모델·법령 인증값과 live AI 모드를 거부. DB 미설정 시 `/ready`는 503    |
| 로컬 실행       | `npm run dev:web`, `npm run dev:api`. 로컬 API access log 비활성                     |
| 저장소 경계     | `.env.local`, `.vercel/`, 가상환경·빌드 산출물·`delete/` 제외. 예시 환경 파일만 추적 |

자동 배포는 DB migration·초기화·코퍼스 수집·임베딩·AI 호출을 실행하지 않는다.
빌드 성공과 실제 동작 성공은 구분한다. 마지막 확인에서는 동일 커밋의 두 배포 READY와 브라우저의 `/health`·`/ready` HTTP 200, DB 성공 표시까지 확인했다.

## 6. 질문·근거·답변 계약

[contracts.py](apps/api/src/law_rag_api/contracts.py)는 독립적인 Pydantic 계약이다. 이 계약으로 질문 HTTP·검색·생성·검증과 최종 결과를 연결한다. 웹 질문 화면과 최종 HTTP의 현재 연결은 위 그림과 아래 실행 흐름에 반영한다.

```mermaid
flowchart TD
    Input["QuestionRequest 검증"] --> Question{"질문 1~4000자 / 공백만은 거부 / 알 수 없는 필드 거부"}
    Question -->|성공| Preserve["입력 공백 보존 / 기준일·사건일·용도·지역 선택 필드"]
    Question -->|실패| Reject["ValidationError / 입력값을 예외 문자열에 숨김"]
    Result["answer_adapter로 결과 검증"] --> Kind{"status로 분기"}
    Kind -->|answered| Evidence["주장과 근거 각각 1~30개 / 주장별 근거 ID 1~20개"]
    Evidence --> Provenance["공식 공개 문서 URL / 버전·원문 ID / 조문·인용 구간 / 시행 기간"]
    Provenance --> Check{"근거 ID 중복 없음 / 모든 참조와 근거 일치 / 기준일 포함 / 인용 길이 일치"}
    Check -->|성공| Accepted["구조 검증 통과 / 의미·실제 원문 일치는 후속 검증"]
    Check -->|실패| Reject
    Kind -->|needs_clarification| Clarify["비어 있지 않은 추가 질문 1~5개"]
    Kind -->|insufficient_evidence| Abstain["검색 결과 없음 / 출처 충돌 / 시점 미지원"]
    Kind -->|out_of_scope| Scope["지원 범위 밖 안내"]
    Clarify --> Accepted
    Abstain --> Accepted
    Scope --> Accepted
    Kind -->|다른 상태·상태별 불필요 필드| Reject
```

- 요청 ID는 UUID, 기준일은 날짜다. 요청의 기준일 생략은 보존하며 실제 날짜 결정·과거 시점 확인은 후속 실행 로직에서 담당한다.
- 인용은 저장 원문의 0부터 시작하는 Unicode code point 위치이며 끝 위치는 제외한다. 프론트의 UTF-16 인덱스로 직접 해석하지 않는다. 시행 종료일은 해당 날짜까지 포함한다.
- 기술적 자원 상한은 법률상 태양광 용량·사업 규모 제한과 무관하다. 원문 전체 대신 필요한 인용만 전달한다.
- 계약은 변경 불가 모델과 tuple을 사용한다. 질문·지역·주장·인용은 `repr`에서 제외한다. 원문·요청·모델 dump·원본 오류 목록을 일반 로그에 기록하지 않는다. `hide_input_in_errors`는 구조화된 `errors()` 결과를 비식별화하지 않으므로 HTTP 오류 매핑에서는 원본 오류를 전달하면 안 된다.
- URL은 출처 유형에 맞는 공식 공개 문서 경로와 식별자만 허용한다. 국가 법령의 law.go.kr 문서 query, 행정규칙의 고정 admRulSeq, KNREC 주택지원 FAQ 1~4쪽·공고6323을 구분한다. OC·키가 포함된 인증 API URL은 거부한다. 이 검사는 실제 URL 접근·법령 진위·주장의 의미를 검증하지 않는다.
- 시스템 실패는 법률상 근거 부족 상태와 구분한다. 실제 법령이 아닌 정상·빈 결과·사건 시점 확인·충돌·과거 미지원 예시는 [test_contracts.py](apps/api/tests/test_contracts.py)에 있으며 평가 정답으로 사용하지 않는다.

### 출처 유형별 좌표와 저장 원문 역검증

[reference_evidence.py](apps/api/src/law_rag_api/reference_evidence.py)는 선택된 참조 청크의 계약 변환과 저장 raw 재파싱을 담당하는 순수 함수다. 이 순수 계약은 아래 통합 검색·생성·Source GET에서 재사용한다. 기존 국가 법령의 실행 경로는 유지한다.

```mermaid
flowchart TD
    Chunk["선택한 reference-units-v1 청크 / manifest hash·확인 시각"] --> Shape["UUID·내부 버전 UUID·종류·인용 길이 / 공식 URL·provider 버전 검사"]
    Shape --> Kind{"출처 유형"}
    Kind -->|행정규칙| Rule["실제 JSON path·조문 hierarchy·시행 시작일 / 기관 날짜 없음"]
    Kind -->|기관 FAQ·공고| Agency["실제 문단 label·HTML raw 구간·투영 구간 / 게시일·항목 기준일·관측 상태 / 조문·시행일·현행 확인일 없음"]
    Rule --> Packed["PackedEvidence / 공개 Evidence와 비공개 출처 좌표 분리 / rank·distance는 SourceDetail에서 제외"]
    Agency --> Packed
    Packed --> Raw["저장 raw를 정본 parser로 재파싱 / 종류·식별자·버전·제목·URL·hash·형식 일치"]
    Raw --> Coordinates{"실제 문단·조문과 좌표가 일치하는가"}
    Coordinates -->|JSON| JSON["실제 section path·indexable·조문 hierarchy·시행일 / 현행 확인은 reported_current 필요"]
    Coordinates -->|HTML| HTML["raw HTML CP 구간 재투영 / knrec-html-text-v1 / 미지원 표·미디어 거부"]
    JSON --> Exact["quote가 실제 본문의 정확한 CP 부분 문자열인지 검사"]
    HTML --> Exact
    Exact --> Verified["원문 일치 / manifest 소속·현재성·적용 가능성은 별도 후속 게이트"]
    Shape -->|불일치| Invalid["invalid_reference_evidence / 상세·원문 로그 없음"]
    Coordinates -->|불일치| False["역검증 false / 모델·DB·네트워크 호출 없음"]
    Raw -->|불일치| False
    Exact -->|불일치| False
    Packed --> Answer["Answered 구조 검사 / legal 주장은 국가 법령·행정규칙만 / guidance는 기관 자료만"]
    Answer --> Date["시행 기간·게시일·항목 기준일과 as_of 검사 / 종료 공고의 현재 답변 거부"]
    Date --> Limit["구조·원문 일치는 의미·개인 자격 검증을 대신하지 않음"]
```

- 웹 [answers.ts](apps/web/src/api/answers.ts)·[sources.ts](apps/web/src/api/sources.ts)는 기존 국가 법령 응답에 명시적으로 추가되는 기본 필드를 수용한다. 법령·행정규칙·공식 안내·사업 공고의 날짜와 위치 계약도 검증하며 위 원문 패널에서 종류에 맞게 표시한다.
- `CitationLocation`은 실제 `article` 또는 `label` 하나만 가진다. HTML source span은 투영된 문단의 Unicode CP 좌표이고, `SourceLocation.html_start/end`는 저장 raw HTML의 별도 CP 좌표다. JSON path·조문을 HTML 자료에 만들어 넣지 않는다.
- 시행일은 규범 자료에만 적용하며 기관 게시일·항목 기준일을 시행일로 바꾸지 않는다. `source_checked_at`은 timezone 필수이며 현행 확인일은 그 KST 날짜보다 미래일 수 없다. `observed_state=closed` 공고는 원문 정보로 표현할 수 있지만 현재 답변 근거로 승인하지 않는다.
- 원문 역검증 함수는 snapshot ID·manifest 소속·최신 관측 선택·검색 범위·법률 의미를 승인하지 않는다. 실제 인용 연결은 선택한 publication 및 정본 청크와 함께 후속 검색/출처 게이트에서 검사해야 한다. 자동 재시도·IO·보존 상태·모델 호출을 추가하지 않았다.
- [test_reference_evidence.py](apps/api/tests/test_reference_evidence.py)는 세 종류의 직렬화·정확한 원문 복원·Unicode 부분 구간·위조 좌표/버전/URL/hash·기관 가짜 조문/시행일·미지원 미디어·종료 공고·법률/안내 주장 역할을 검사한다. 기존 법령 계약 검사는 유지한다.

### 진행·종료 이벤트 계약 (HTTP/SSE 연결 전)

[events.py](apps/api/src/law_rag_api/events.py)는 요청 UUID·1부터 시작하는 sequence·event로 wire 계약을 정의한다. 진행 이벤트는 단계 이름만 포함하며 모델의 미확정 답변 조각을 받지 않는다.

```mermaid
flowchart TD
    Event["event_adapter / 알 수 없는 필드·타입 거부"] --> Kind{"progress / completed / failed / cancelled"}
    Kind -->|progress| Phase["accepted / retrieving / generating / validating"]
    Kind -->|completed| Answer["Answer 계약 + 이벤트와 답변 UUID 일치"]
    Kind -->|failed| Error["고정 오류 코드·retryable·선택 retry_after_seconds / 외부 오류 상세 없음"]
    Kind -->|cancelled| Cancel["사용자 취소 / 연결 해제"]
    Phase --> Guard
    Answer --> Guard
    Error --> Guard
    Cancel --> Guard
    Guard{"EventSequence.accept / 종료 전·동일 UUID·연속 sequence"} -->|실패| Reject["ValueError / 기존 상태 보존"]
    Guard -->|성공| Advance["last_sequence 갱신"]
    Advance --> Terminal{"종료 이벤트인가"}
    Terminal -->|아니요| Wait["다음 이벤트 대기"]
    Wait --> Event
    Terminal -->|예| Closed["terminated / 이후 모든 이벤트 거부"]
    EOF["EventSequence.finish / 스트림 끝 확인"] --> End{"종료 이벤트 수신 여부"}
    End -->|예| Done["완전한 스트림"]
    End -->|아니요| Incomplete["ValueError / 중간 종료"]
```

- `failed` 코드는 잘못된 요청·요청 한도·예산·시간 초과·외부 서비스 불가·잘못된 응답·내부 오류다. 법률상 근거 부족과 분리한다.
- 종료 이벤트는 completed·failed·cancelled 중 하나만 수락한다. 빈 결과나 추가 질문도 성공적으로 검증된 실행 결과이면 completed의 Answer에 담긴다.
- EventSequence는 호출자가 직렬로 사용하는 요청 내 메모리 검증기다. 실행 취소·단일 종료와 최종 HTTP 전송은 아래에 연결했다. SSE는 아래에 연결했고 HTTP 연결 종료는 아래 수명 경계가 취소로 전달하며 영속 재개·소유권·멱등성은 아직 없으며 의미 검증은 별도 평가 대상이다. completed에는 검증 게이트를 거친 최종 결과만 담는다.
- 두 union adapter에도 입력값 숨김을 명시한다. raw `ValidationError.errors()`를 로그·응답에 내보내지 않는 경계는 동일하다. 종료 뒤 진행·중복 종료·누락 sequence·다른 요청 혼입·중간 EOF는 [test_events.py](apps/api/tests/test_events.py)로 검증한다.

### 공식 법령 API 전송 (수집·파싱·HTTP 질문 경로 연결 전)

[law_api.py](apps/api/src/law_rag_api/law_api.py)의 LawAPI는 인증값·타임아웃·opener를 주입받는다. 조회 주소는 HTTPS www.law.go.kr/DRF 두 경로로 고정하며, 재시도·DB 쓰기·코퍼스 수집은 실행하지 않는다.

```mermaid
flowchart TD
    Start["LawAPI / OC SecretStr·timeout 0초 초과~30초"] --> Mode{"search / get_law / get_administrative_rule"}
    Mode -->|search| Search["query 1~200자 / page 1 이상 / display 1~100 / bool 수치 거부"]
    Search --> Version["target eflaw / 현행 nw=3 또는 연혁 nw=1 / sort lasc"]
    Mode -->|get_administrative_rule| RuleID["양수 버전 ID / target admrul / JSON 고정"]
    RuleID --> Request
    Mode -->|get_law| ID["법령 ID 또는 MST 하나만 / 숫자 1~20자리"]
    ID --> Historical{"MST인가"}
    Historical -->|예| Date["시행일 필수 / efYd YYYYMMDD"]
    Historical -->|아니요| Current["현행 ID / 날짜 동반 시 무시하지 않고 거부"]
    Version --> Request["JSON 기본 또는 명시적 XML / OC 포함 공식 GET / 리다이렉트 금지"]
    Date --> Request
    Current --> Request
    Request --> HTTP{"HTTP·연결 결과"}
    HTTP -->|401·403| Auth["authentication_failed"]
    HTTP -->|429| Rate["rate_limited"]
    HTTP -->|404| Missing["invalid_identifier"]
    HTTP -->|지연| Timeout["timeout"]
    HTTP -->|리다이렉트·기타 HTTP·연결 실패| Fail["unavailable"]
    HTTP -->|성공| Read["8MiB + 1byte까지 읽기 / 응답 자원 닫기"]
    Read --> Size{"8MiB 초과·빈 본문 여부"}
    Size -->|초과| Large["response_too_large / 잘린 문서 반환 안 함"]
    Size -->|빈 본문| Invalid["invalid_response"]
    Size -->|정상 JSON| JSON["JSON object 검사 / result·msg 오류 봉투 검사"]
    JSON -->|인증·신청 오류| Auth
    JSON -->|도메인 오류| Domain["domain_validation_failed / 자동 fallback 아직 없음"]
    JSON -->|잘못된 형식·알 수 없는 오류| Invalid
    JSON -->|통과| Raw["LawPayload / 본문 bytes는 repr 제외"]
    Size -->|정상 XML| Raw
```

- 연결·읽기 소켓 timeout 기본 15초와 응답 8MiB 상한을 둔다. 전체 수집 작업의 누적 시간·횟수·취소 경계는 후속 수집 이슈에서 다룬다. 자동 재시도가 없어 한 호출에서 중복 요청을 실행하지 않는다.
- HTTPError 응답과 성공 응답을 닫고, 외부 예외의 URL·인증값·본문을 예외 메시지나 일반 로그에 남기지 않는다. 경로 선택·식별자 검증·인증 주입은 코드가 담당한다.
- 반환값은 전송된 원문이며 법률 근거로 승인된 문서가 아니다. JSON 내부 법령 구조와 XML의 안전한 파싱·빈 결과·업무 오류 판별은 후속 파서 이슈가 담당한다.
- 현행 ID 조회는 항상 현행이다. 연혁은 목록의 MST·실제 시행일 조합으로 본문을 지정한다. 현재와 과거 사건의 모든 관련 법령·자치법규가 완전하게 수집되었다고 보장하지 않는다.
- 공식 계약 근거: [현행·연혁 목록 nw](https://open.law.go.kr/LSO/openApi/guideResult.do?htmlName=lsEfYdListGuide), [ID·MST·시행일 본문](https://open.law.go.kr/LSO/openApi/guideResult.do?htmlName=lsEfYdInfoGuide). lsHistory 전용 페이지는 HTML 안내이므로 JSON 수집 경로로 사용하지 않는다.
- [test_law_api.py](apps/api/tests/test_law_api.py)는 식별자·시점·인증·지연·크기·실패·자원 정리를 검증한다. 실제 OC로 현행 목록과 단건 JSON 응답을 확인했으며 원문은 테스트 로그·저장소에 복사하지 않았다.

### 행정규칙 고정 버전 읽기와 원문 위치 보존

[administrative_rules.py](apps/api/src/law_rag_api/administrative_rules.py)는 주입된 LawAPI로 버전 하나를 읽고 변경 불가 AdministrativeRule을 반환한다. 함수 자체는 DB·임베딩을 실행하지 않으며 수동 store_reference와 index_reference가 저장·색인에 연결한다. 질문 HTTP는 저장·색인을 마친 자료를 아래 통합 검색 경계에서 읽는다.

```mermaid
flowchart TD
    Input["load_administrative_rule / 규칙 ID·버전 ID·수집 시각"] --> Context{"양수 숫자 ID 1~20자리 / timezone 존재"}
    Context -->|실패| Reject["고정 오류 코드 / 외부 호출 전 종료"]
    Context -->|통과| Fetch["get_administrative_rule / target admrul / ID=버전 / JSON"]
    Fetch --> Transport["공식 HTTPS / 리다이렉트 금지 / 호출 간격 / 기본 15초 / 최대 8MiB"]
    Transport -->|연결·인증·429·크기·형식 실패| Failure["안전한 LawAPIError / Retry-After 보존 / 재시도·HTML·법령 fallback 없음"]
    Transport -->|성공·응답 닫기| Parse["JSON 형식 확인 / 직접 파서 입력도 크기·timezone 검사 / 과도한 중첩 거부"]
    Parse --> Root{"AdmRulService·기본정보 / 요청 규칙 ID와 버전 일치"}
    Root -->|실패| Reject
    Root -->|통과| Meta{"현행여부 Y 또는 N / 실제 발령일·시행일 / 제목·발령번호"}
    Meta -->|실패| Reject
    Meta -->|통과| Body{"조문내용 문자열 하나 또는 비어 있지 않은 목록 / 최대 20000개"}
    Body -->|형식 오류| Reject
    Body -->|통과| Sections["각 문자열 그대로 / JSON 필드 경로 / Unicode 범위 0부터 원문 길이"]
    Sections --> Article{"조문 번호로 시작하고 인라인 이미지 없음"}
    Article -->|예| Indexable["article_number 보존 / indexable=true"]
    Article -->|아니요| Unprocessed["제목·이미지·기타 문구 원문 보존 / 미처리 위치 기록"]
    Indexable --> Any{"검색 가능한 조문 하나 이상"}
    Unprocessed --> Any
    Any -->|없음| Reject
    Any -->|있음| Other["부칙·첨부·제개정이유·기타 비어 있지 않은 필드도 미처리 경로 기록 / 첨부 다운로드 없음"]
    Other --> Result["AdministrativeRule / administrative_rule:ID / 버전 고정 공개 URL / raw SHA-256 / 원문 bytes"]
    Result --> Boundary["현행 플래그는 관측값 / 과거 유효기간·첨부 내용 추정 없음 / 저장·색인·법률 근거 승인 없음"]
```

- 외부 본문은 실행 지시가 아닌 자료다. 원문·조문 텍스트는 repr에서 숨기고, 오류에는 인증값·URL·본문을 넣지 않는다. 전송 응답은 실패·취소 시에도 닫으며 KeyboardInterrupt를 성공이나 재시도로 바꾸지 않는다.
- 현행여부 N도 원문 관측으로 보존하지만 종료일이나 과거 적용 가능성을 만들지 않는다. 제목·목록에 섞인 비조문·이미지·부칙·첨부는 원문에 남기고 검색 가능한 본문으로 승격하지 않는다.
- [구조·실패·정확한 필드 범위 테스트](apps/api/tests/test_administrative_rules.py)의 fixture는 법률 정답이 아닌 합성 구조 자료다. 실제 공식 응답의 28개 항목·22개 조문에 대해 필드 경로와 Unicode 범위를 확인했다. 모델 호출·DB 쓰기는 없었다.
- 공식 전송 계약: [행정규칙 본문 API](https://open.law.go.kr/LSO/openApi/guideResult.do?htmlName=admrulInfoGuide). 저장·발행은 아래 RAG-81/82 수동 흐름에 연결됐으며 검색·근거 검증은 RAG-79의 미구현 범위다.

### 주택지원 FAQ·공고 단건 읽기 계약

[agency_documents.py](apps/api/src/law_rag_api/agency_documents.py)는 Python 표준 HTMLParser와 기존 리다이렉트 차단·Retry-After 파서를 재사용한다. 단건 읽기 함수는 DB·임베딩을 실행하지 않으며 수동 저장·색인 명령이 이를 연결한다. 질문 HTTP는 저장·색인을 마친 자료를 아래 통합 검색 경계에서 읽는다.

```mermaid
flowchart TD
    Input["load_knrec_page / kind·명시 page·수집 시각 / opener 주입 가능"] --> Context{"timezone / FAQ page1~4 또는 공고6323 page1 / timeout 0초 초과~30초"}
    Context -->|실패| Reject["고정 AgencyDocumentError / IO 이전 종료"]
    Context -->|통과| URL["www.knrec.or.kr HTTPS / 주택지원 FAQ 또는 공고6323 고정 URL"]
    URL --> Fetch["GET1회 / 리다이렉트 금지 / 기본15초 / 2MiB+1byte / 응답 context 종료"]
    Fetch -->|429| Rate["Retry-After 보존 / 응답 닫기 / 재시도 없음"]
    Fetch -->|timeout·연결·기타 HTTP| Fail["안전한 오류 코드 / 원문·URL·비밀값 미출력"]
    Fetch -->|성공| Parse["직접 파서도 크기·timezone 검사 / 엄격한 UTF-8 / 최대20000개 element·중첩128미만"]
    Parse --> Tree["HTML element·원문 Unicode 시작/끝 / script·style 실행 안 함 / text projection v1"]
    Tree --> Kind{"FAQ / 공고"}
    Kind -->|FAQ| Identity["선택 카테고리 주택지원·요청 page 대조 / 중첩 paging wrapper 지원"]
    Identity --> Rows["faq_list 직접 li1~100개 / 질문·답변·항목 기준일 / HTML 필드 범위"]
    Rows --> Date["항목별 날짜 각각 보존 / 누락은 unknown / 잘못된 날짜·구조는 거부"]
    Kind -->|공고| Notice["게시일·공고번호·제목·본문 위치 / 종료=closed·접수중=open·나머지unknown"]
    Notice --> Attachment["첨부 label·locator만 unread로 보존 / 부재도 미검토 / JS·외부 링크 실행·추적 없음"]
    Attachment --> Correction["제목의 수정·정정 표시만 관측 / 갱신일·효력기간·정정 이력 추정 없음"]
    Date --> Result["AgencyDocument / 유형별 namespace·URL·조회일·raw SHA-256 버전 / 원문 repr 제외"]
    Correction --> Result
    Result --> Limits["기관 설명과 법률 규범 구분 / HTML 텍스트 projection과 raw 범위 구분 / 다른 페이지·이미지·표·자격·금액 미검토"]
    Limits --> Future["수동 store_reference → index_reference 연결 / 질문 검색·인용 RAG-79 미구현"]
    Input -. 취소 .-> Cancel["KeyboardInterrupt 전달 / 읽기 응답 닫기 / 성공·자동 재시도 없음"]
```

- section의 `html_start/html_end`는 UTF-8을 해독한 전체 HTML의 Unicode 범위다. `text`는 엔티티를 해독하고 br을 줄바꿈으로 바꾸며 script/style을 제외하는 `knrec-html-text-v1` projection이다. 두 좌표를 동일한 원문 글자 위치로 취급하지 않는다. 같은 URL 본문 변경은 새 raw hash 버전으로 남긴다.
- FAQ 전체에 하나의 기준일을 부여하지 않는다. 공고의 연도·게시일·접수중 표시도 개인 자격이나 현재 신청 가능성을 승인하지 않는다. 미수집 페이지·부칙에 해당하는 외부 규정·정정 이력·HWPX/PDF 첨부·이미지·표 해석은 별도 미검토로 남기며 형식 변환을 성공한 것처럼 표시하지 않는다.
- 이 단계는 HWPX를 열지 않으므로 압축/XML 추출기를 추가하지 않았다. 첨부 locator는 데이터일 뿐 실행 권한이 아니며 단건 HTML 조회 중 추가 다운로드를 하지 않는다. 전체 원문은 비공개 후속 저장 대상이고 공개 fixture는 합성 구조 자료다.
- [test_agency_documents.py](apps/api/tests/test_agency_documents.py)는 날짜 혼재·종료/정정·첨부 미확보·동일 URL 변경·범위 복원·다른 카테고리/페이지·잘림·구조/크기·429·취소·무추적을 검증한다.

### 이종 공식 자료 정본·조회 관측 저장

[reference_models.py](apps/api/src/law_rag_api/reference_models.py), [reference_storage.py](apps/api/src/law_rag_api/reference_storage.py), [명시적 수동 명령](apps/api/src/law_rag_api/store_reference.py), [migration0009](apps/api/migrations/versions/0009_reference_snapshots.py)는 private legal 스키마에 행정규칙·기관 안내·공고를 저장한다. 기존 법령 테이블과 벡터 테이블은 유지한다.

```mermaid
flowchart TD
    CLI["store_reference / kind·명시 rule ID+version 또는 FAQ page·공고6323"] --> Config{"DB 설정 / localhost·개발 환경 또는 명시 allow-remote"}
    Config -->|실패| Reject["고정 오류·종료 / 외부 수집·DB 연결 없음"]
    Config -->|통과| Read["행정규칙 또는 KNREC 단건 읽기 / HTTP 완료·자원 닫기 / 모델 없음"]
    Read -->|인증·조회·취소 실패| ReadFail["안전한 오류 / 취소130 / DB 연결 안 함"]
    Read --> Document["변경 불가 읽기 정본 / 조회 시각 포함"]
    Document --> Canonical["저장 직전 raw를 같은 계약으로 재파싱 / 요청 식별자·URL·hash·본문 위치·메타데이터 일치 검사"]
    Canonical -->|불일치·형식 실패| Reject
    Canonical -->|통과| Meta["JSONB 정본 metadata / 날짜·현행 관측·항목별 기준일·종료·첨부 unread / effective_until 미확인 NULL"]
    Meta --> Begin["단일 DB 트랜잭션 / SQL10초·lock5초 / HTTP·모델 없음"]
    Begin --> Source["reference_sources / source_kind+external_id unique / namespace source_key PK / 충돌 시 재사용"]
    Source --> LockSource["같은 source 행 FOR UPDATE / 수집 관측·공개 전환 직렬화"]
    LockSource --> Snapshot["reference_snapshots / source_key+version_key+raw hash unique / raw·형식·최초조회·정본 metadata"]
    Snapshot --> New{"새 snapshot인가"}
    New -->|예| Observation["reference_observations / snapshot ID+조회시각 복합 PK / 중복은 재사용"]
    New -->|아니요| Compare{"기존 metadata·형식 일치"}
    Compare -->|불일치| Conflict["reference_metadata_conflict / 덮어쓰기 없이 rollback"]
    Compare -->|일치| Observation
    Observation --> Commit["commit / StoredReference / snapshot ID·신규여부·조회 관측 신규여부"]
    Begin -->|DB 실패·중간 단계 실패| Rollback["전체 rollback / 안전한 reference_storage_unavailable / 기존 자료 유지"]
    Snapshot -. DB 제약 .-> Integrity["raw SHA-256·크기·형식·JSON object 검사 / FK 삭제 제한"]
    Observation -. UPDATE·DELETE .-> Immutable["기존 append-only trigger 재사용 / snapshot·관측 수정·삭제 거부"]
    Snapshot -. UPDATE·DELETE .-> Immutable
    Source -. 브라우저 접근 .-> Private["세 테이블 RLS 활성 / PUBLIC·anon·authenticated 권한 회수 / 공개 정책 없음"]
    Commit --> Close["engine dispose / DB 연결 반환 / raw·URL·키 미출력"]
    Conflict --> Close
    Rollback --> Close
    Close --> Boundary["원문 저장 완료 / 별도 index_reference가 색인·발행 / 질문 검색·적용 승인과 구분"]
```

- `administrative_rule:33702`와 법령의 숫자 ID·기관 자료 ID를 섞지 않는다. 행정규칙은 공식 버전 일련번호와 raw hash를 함께 보존하고, 기관 HTML 버전은 raw hash다. 같은 버전·URL의 원문 변경도 이전 snapshot을 덮어쓰지 않는다.
- 동일 raw를 다시 조회하면 snapshot을 재사용하고 별도의 조회시각 관측을 추가한다. 동일 snapshot·동일 시각의 재실행은 관측도 중복 생성하지 않는다. 새 확인 시각으로 최초 수집 시각이나 원문을 변경하지 않는다.
- 모델이 만든 메타데이터를 저장하지 않는다. 입력 dataclass라도 raw 재파싱 결과와 일치해야 저장하며, 기존 snapshot의 메타데이터 충돌은 자동 수정하지 않는다. NULL 날짜·현행 플래그·종료/첨부 미검토 상태를 유효기간이나 법률 승인으로 승격하지 않는다.
- 로컬 개발 DB에 migration0009를 명시 적용하고 실제 행정규칙·FAQ page1·공고를 각각 저장했다(3 sources·3 snapshots·3 observations, 모델0회). 새 프로세스의 동일 raw·조회시각 재실행도 snapshot/관측 신규0개였다. 기존 국가 법령6개 raw hash·snapshot과 벡터1276행(v1/v2 포함)을 보존했다. 운영 DB에는 적용하지 않았다.
- [저장 통합검사](apps/api/tests/test_reference_storage.py)는 타입/숫자 ID 충돌·버전/원문 변경·정확한 위치·조회시각·중간 실패 원자성·변조 거부·append-only·브라우저 역할 차단을 검증한다. [수동 명령 검사](apps/api/tests/test_store_reference.py)는 원격/Production 명시 확인·HTTP 종료 후 DB 연결·취소를 검사한다. 기존 [법령 migration 검사](apps/api/tests/test_source_schema.py)의 모델 대조·왕복·정본 호환도 유지한다.

### 이종 정본의 위치 보존 청크

[reference_chunks.py](apps/api/src/law_rag_api/reference_chunks.py)는 정본을 재파싱해 일치 여부를 확인한 뒤 LangChain Document로 변환한다. `reference-units-v1`은 기존 법령의 `law-units-v3`와 별개다. [law_chunks.py](apps/api/src/law_rag_api/law_chunks.py)의 동일한 범위 분할 함수를 재사용하며 법령의 기존 ID·분할 경계는 유지한다.

```mermaid
flowchart TD
    Input["ReferenceDocument·snapshot UUID / size32~4000·overlap 절반 미만·작업20000 이하"] --> Validate{"분할 설정·raw 재파싱·source/공식 버전·정본 전체 일치"}
    Validate -->|실패| Reject["고정 오류 / IO·모델 호출 없음"]
    Validate -->|통과| Version["내부 index version UUID / namespace+공식 버전 / 실제 provider version_key와 구분"]
    Version --> Kind{"행정규칙 / 기관 HTML"}
    Kind -->|행정규칙| Rule["실제 조문 번호·JSON 필드 경로·원문 Unicode 범위"]
    Rule -->|표제·이미지·복수 조문 혼합 필드| Skip["정확한 위치와 미처리 사유 / 임베딩 제외 / raw 보존"]
    Kind -->|기관 HTML| HTML["원문 HTML 범위 재투영 / knrec-html-text-v1·원래 text 일치"]
    HTML -->|표·이미지·프레임 등 미지원| Skip
    HTML -->|통과| Agency["실제 항목 제목·항목별 기준일·모집 상태 / article_number 없음"]
    Rule -->|실제 단일 조문| Split["기존 text_ranges / 원문 범위만 분할 / 단위 사이 합치기 없음"]
    Agency --> Split
    Split --> Budget{"공백 창 포함 작업 수가 한도 이내"}
    Budget -->|초과| Reject
    Budget -->|공백만 존재| Empty["범위·empty_or_whitespace 기록 / 청크 생성 안 함"]
    Budget -->|유효 텍스트| Identity["schema+source namespace+provider version+snapshot+raw hash+section 위치+start/end+분할 규격 → 안정 UUID"]
    Identity --> Docs["LangChain Document / 정확한 부분 문자열·유형·URL·날짜/상태·미검토·JSON 또는 HTML 위치"]
    Docs --> Result["ReferenceChunks / documents repr 제외 / skipped 위치·사유"]
    Skip --> Result
    Empty --> Result
    Result --> Boundary["순수 청크 결과 / 수동 색인에 전달 / 함수 자체의 벡터 쓰기·법률 승인 없음"]
```

- 행정규칙의 인용 범위는 원래 JSON 문자열 기준이고 기관 자료는 명시한 HTML 필드를 재투영한 text 기준이다. HTML 범위와 투영된 텍스트의 offset을 혼용하지 않는다. 기관 자료에는 조문 번호를 만들지 않으며 미확인 시행/종료일을 채우지 않는다.
- 유형·항목 기준일·종료·첨부 unread·미검토를 메타데이터에 보존한다. 제목·이미지·표·하나의 필드에 여러 조문이 섞인 미지원 형태는 위치를 남기고 제외한다. 색인 가능한 청크를 만들었다는 사실은 법률 근거 승인이나 현재 개인 지원 자격의 확정이 아니다.
- [test_reference_chunks.py](apps/api/tests/test_reference_chunks.py)는 정확한 JSON/HTML 범위·한글/결합문자·유형/날짜·가짜 조문 방지·안정 ID·변경 ID 분리·이미지/표 제외·변조·공백 작업 예산을 검증한다. DB·모델을 호출하지 않는다.

### 이종 정본 수동 색인과 원자적 공개 목록

[reference_publication.py](apps/api/src/law_rag_api/reference_publication.py), [index_reference.py](apps/api/src/law_rag_api/index_reference.py), [migration0010](apps/api/migrations/versions/0010_reference_index.py)가 저장된 이종 정본을 별도 벡터·manifest에 연결한다. 국가 법령의 manifest 계산·원문 메타데이터 대조, 기존 모델/배치/RPM·벡터 어댑터를 재사용한다. 질문 검색·인용 HTTP는 아래 출처별 선택 경계에서 국가 법령과 참조 자료를 함께 사용한다.

```mermaid
flowchart TD
    CLI["index_reference --snapshot / Settings / 명시 운영자 실행"] --> Guard{"DB 설정 / localhost 개발 또는 명시 allow-remote"}
    Guard -->|실패| Fail["고정 오류 / 모델·공개 변경 없음"]
    Guard -->|통과| Read["짧은 DB 읽기 종료 / reference source+snapshot / raw·hash·공식 버전·형식·정본 metadata 재파싱 대조"]
    Read -->|누락·불일치·유효 청크 없음| Fail
    Read --> Chunks["reference-units-v1 / 실제 JSON·HTML 위치 / 유형·날짜·종료·첨부 미검토 보존"]
    Chunks --> Context["공유 embed_index_documents / provider budget·PGVectorStore reference context"]
    Context -->|모델 미설정·저장소 실패| Fail
    Context --> Existing["기존 embed_and_store / 전체 ID 사전 재조회·fingerprint 검사"]
    Existing -->|충돌·체크포인트·시간 실패| Fail
    Existing -->|전부 이미 저장| Reuse["모델0회 / 기존 청크 재사용"]
    Existing -->|누락| Embed["선정 NVIDIA passage / 배치8·최대40호출·300초 / 동일 DB40RPM·429 cooldown"]
    Embed -->|요청 실패·예산/시간 한도| Partial
    Embed --> Store["별도 reference_chunks / 원형4096차원 / append-only / DB 작업 뒤 연결 반환"]
    Store --> Complete{"요청 청크 전부 저장됨"}
    Complete -->|아니요| Partial["incomplete / 부분 행·이전 공개 목록 보존 / 새 명령·메모리 report 재시도 경계"]
    Complete -->|예| Publish["publish_reference_snapshot / 원문·청크 재구성 / 공통 manifest IDs·SHA-256"]
    Reuse --> Publish
    Publish --> Lock["짧은 트랜잭션 / SQL10초·lock5초 / source FOR UPDATE / 수집도 같은 잠금"]
    Lock --> Latest{"동일 source+공식 버전의 최신 조회 snapshot / 동률·미확인·구버전 거부"}
    Lock -->|DB·잠금·SQL 실패| Rollback
    Latest -->|실패| Rollback["rollback / 이전 완료 manifest 유지 / 안전한 오류"]
    Latest -->|통과| Verify["정확한 ID 전체·nonzero vector·모델/분할 규격·canonical 텍스트·위치/metadata 검증"]
    Verify -->|누락·불일치| Rollback
    Verify --> Pointer["published_references / 내부 index version UUID PK / snapshot·source·provider version 복합 FK / 미처리 사유 JSON"]
    Pointer -->|DB·FK 실패| Rollback
    Pointer --> Commit["원자적 commit / index_ready / 모델 호출 수·청크 수만 보고"]
    Commit --> View["security_invoker published_reference_chunks / manifest 전체 행 수 일치 시에만 노출 / RLS·브라우저 권한 없음"]
    Partial --> Close["async context 종료 / SDK·PGEngine·DB engine 정리"]
    Rollback --> Close
    View --> Close
    CLI -. 취소 .-> Cancel["KeyboardInterrupt130 / 모델 호출·재시도 중단 / 완료로 보고하지 않음"]
    Cancel --> Close
    Close --> Boundary["자료 색인 가용성 / 비현행·종료·날짜/첨부 미확보를 법률 적용 승인으로 바꾸지 않음 / 검색·인용 RAG-79 미구현"]
```

- `reference_chunks`는 별도 migration이 생성한다. 기본 법령 쓰기는 reference 청크 규격을 거부하고, 공유 어댑터의 reference corpus만 새 테이블을 쓴다. 내부 index version UUID는 source namespace와 공식 버전으로 계산한 식별자이며 provider의 실제 ID를 대신한 것처럼 표시하지 않는다. 원문 변경·분할 변경의 청크는 기존 행을 덮어쓰지 않는다.
- 공개 목록의 전환은 전체 canonical 청크 검증 뒤에만 수행한다. 최신 관측 미확인·동률·부분 적재·메타데이터 충돌은 rollback하며 이전 완전본과 벡터를 유지한다. 새 공식 버전은 이전 버전의 manifest도 보존한다. 후속 질의 검색에서는 최신성·기준일·자료 유형을 별도로 확인해야 하며 저장소의 무조건 search를 사용자 검색으로 사용하지 않는다.
- 모델 호출 동안 수집·공개 트랜잭션을 잡지 않는다. 같은 DB의 기존40RPM 계정 슬롯·최대40호출/300초·배치8·메모리 실패 report·새 프로세스의 영속 벡터 재사용을 그대로 쓴다. 저장하지 못한 vector/시도 수를 새 프로세스의 영속 실행 이력으로 취급하지 않는다. 모델을 자동 활성화하거나 startup/배포/HTTP에서 색인하지 않는다.
- 로컬 개발 DB에 migration0010을 명시 적용하고 실제 행정규칙22·FAQ10·공고1개 청크를 색인·발행했다(총33개, 선정 임베딩3+2+1=6회). 새 프로세스 CLI 재실행3건은 모두 모델0회였다. 공개 목록의 정확한 ID·원문/분할 규격을 대조했고 기존 법령6개 snapshot·벡터1276행과 이종 원문3개를 보존했다. 운영 DB·운영 AI 설정은 변경하지 않았다.
- [공개 통합검사](apps/api/tests/test_reference_publication.py)는 부분 적재·새 원문/공식 버전·분할 변경·동률·새 프로세스 재사용·다른 corpus 거부·권한/불변성·동시 수집 잠금을 검사한다. [수동 명령 검사](apps/api/tests/test_index_reference_cli.py)는 공유 reference 배치 선택·부분 실패·원격 확인·AI 비활성 유지·취소/정리를 확인한다. 기존 국가 법령 공개/CLI 검사도 유지한다.

### 법령 JSON 도메인 변환

[law_documents.py](apps/api/src/law_rag_api/law_documents.py)는 전송·DB·모델 SDK 없이 byte 원문과 timezone이 있는 수집 시각을 받아 변경 불가 LawDocument·Provision을 만든다.

```mermaid
flowchart TD
    Input["JSON bytes + collected_at"] --> Time{"수집 시각에 timezone 존재"}
    Time -->|아니요| Invalid["LawParseError / 원문 없이 고정 코드"]
    Time -->|예| Root["JSON object / 법령·기본정보·조문 필수"]
    Root --> Meta["법령 ID 숫자 / 법령키·제목 필수 문자열 / 공포일·시행일 각각 YYYYMMDD 실제 날짜"]
    Meta --> Rows["조문단위 단일 object 또는 비어 있지 않은 list"]
    Rows --> Article["조문번호 필수 / 가지번호·제목·조문 시행일 선택"]
    Article --> Tree["조·항·호·목 재귀 / 각 단위의 번호·정확한 text 조각·자식 순서 유지"]
    Tree --> Text{"내용은 문자열 또는 문자열 목록 / 내용도 자식도 없는 단위 거부"}
    Text -->|성공| Document["LawDocument / 공포일·시행일·수집일 구분 / 원본 bytes 그대로 보존"]
    Text -->|실패| Invalid
    Root -->|잘못된 형식·누락| Invalid
    Meta -->|잘못된 타입·날짜| Invalid
    Rows -->|잘못된 자식 타입| Invalid
```

- 원문은 공백·개행·조각 순서를 자르거나 바꾸지 않는다. singleton object와 목록은 공식 직렬화 차이로 처리한다. 알 수 없는 추가 필드도 raw_source에 그대로 보존한다.
- 필수 법령 날짜의 빈 값·0·잘못된 달력 날짜·다른 표기를 추정하지 않고 거부한다. 선택 조문 시행일의 누락·빈 문자열은 미확인(None)이다. 수집일을 시행일로 대신하지 않는다. 소급 적용 가능성이 있으므로 공포일과 시행일의 선후를 임의의 법률 규칙으로 제한하지 않는다.
- 부칙·별표·개정문·제개정이유 등도 원본 전체에 보존되지만 현재 Provision으로 변환하는 범위는 본칙 조·항·호·목이다. 부칙·별표의 검색용 정규화·청크 처리는 후속 작업이며 현재 검색이 제공된다고 표시하지 않는다.
- [공식 응답 발췌 fixture](apps/api/tests/fixtures/official_law_excerpt.json)는 필수 메타데이터와 대표 조문만 담은 구조 검사 예시다. 법률 정답·완전한 코퍼스가 아니다. 실제 전체 응답은 임시 환경에서 조문 59개 변환과 원문 보존을 확인했다.
- [test_law_documents.py](apps/api/tests/test_law_documents.py)는 실제 발췌·단일/복수 구조·필드 누락·날짜·잘못된 자식·가지번호·알 수 없는 필드·입력 미노출을 검증한다.

### JSON 우선·XML 스키마 폴백 (수집 상태 저장 전)

[law_loading.py](apps/api/src/law_rag_api/law_loading.py)의 load_law는 같은 ID 또는 MST·시행일을 유지하면서 최대 2번 요청한다. 인증·네트워크 실패를 다른 형식으로 우회하지 않는다.

```mermaid
flowchart TD
    Start["load_law / 참조·수집 시각"] --> JSON["get_law JSON 1회"]
    JSON -->|전송 오류| Transport["LawLoadError / json_transport·고정 코드"]
    JSON --> Parse["parse_law_json / 도메인 스키마 검증"]
    Parse -->|성공| Identity["요청한 법령 ID·시행일과 일치 확인"]
    Identity -->|일치| Result["LoadedLaw / format JSON / fallback_reason 없음"]
    Parse -->|LawParseError| Reason["json_schema 오류 코드 보존"]
    Identity -->|불일치| Reason
    Reason --> XML["같은 참조로 get_law XML 1회"]
    XML -->|전송 오류| XTransport["LawLoadError / xml_transport·폴백 사유"]
    XML --> Security["8MiB / defusedxml / DTD·엔티티·외부 참조 금지"]
    Security --> Convert["속성·반복 태그·정확한 leaf text 보존 / 깊이 32 / 혼합 본문·속성 충돌 거부"]
    Convert --> Schema["같은 JSON 도메인 검증·ID·시행일 확인"]
    Schema -->|성공| XResult["LoadedLaw / format XML / 원래 XML bytes·폴백 사유"]
    Security -->|실패| Failure["LawLoadError / xml_schema·폴백 사유 / 성공으로 처리 안 함"]
    Convert -->|실패| Failure
    Schema -->|실패| Failure
```

- JSON/XML 모두 같은 LawDocument·Provision을 만족한다. 원문은 source_format과 raw_source로 구분한다. 공식 응답의 형식별 공백 차이를 강제로 덮어쓰지 않는다. 검색용 정규화와 원문 위치 매핑은 후속 작업이다.
- load_law의 도메인 스키마 오류와 공식 API의 호스트 도메인 검증 오류는 다르다. API의 authentication_failed·domain_validation_failed·timeout·잘못된 HTTP 응답은 즉시 실패하며 XML로 재요청하지 않는다.
- XML 단건 파서는 법령 root만 허용한다. defusedxml은 외부 XML의 DTD·엔티티 확장을 차단하기 위한 의존성이다. [Python XML 보안](https://docs.python.org/3/library/xml.html#xml-vulnerabilities), [defusedxml](https://github.com/tiran/defusedxml)을 근거로 선택했다.
- LawLoadError의 stage·code·fallback_reason은 고정된 내부 사유이며 인증값·원문을 포함하지 않는다. 실제 DB 수집 상태 기록은 RAG-43 범위다. 실패 시 HTML·PDF·다른 출처로 자동 우회하지 않는다.
- 실제 공식 JSON/XML 전체 응답에서 ID·버전·시행일 일치와 XML 원문 보존을 확인했다. [test_law_loading.py](apps/api/tests/test_law_loading.py)는 실제 발췌·형식별 계층·두 형식 실패·다른 법령 혼입·인증 비우회·DTD 차단을 검증한다.

### 공식 법령 목록 순회

[law_listing.py](apps/api/src/law_rag_api/law_listing.py)는 LawSearch 메타데이터와 법령 참조를 검증하고, 완전한 목록을 얻었을 때만 tuple을 반환한다. 부분 수집을 성공 목록으로 전달하지 않는다.

```mermaid
flowchart TD
    Start["collect_law_list / page_size 기본100·최대100 / max_pages 기본20·최대100"] --> Budget["호출 시작 간 최소 간격 기본1초 / clock·pause 주입"]
    Budget --> Fetch["JSON search / 현행 또는 연혁 / 페이지 1부터"]
    Fetch -->|전송·429·파싱 실패| Error["LawListingError / 고정 code·실패 page / 재시도 없음"]
    Fetch --> Parse["LawSearch resultCode 00 / 숫자 page·totalCnt / ID·MST·제목·두 날짜 검증"]
    Parse --> First{"첫 페이지인가"}
    First -->|예| Total["totalCnt 고정 / 예산보다 많으면 즉시 실패"]
    First -->|아니요| Check
    Total --> Check["요청 페이지 일치 / totalCnt 불변 / 남은 예상 행 수와 실제 행 수 일치"]
    Check -->|실패| Error
    Check --> Versions["MST·시행일 중복 없는지 확인 / 같은 법령의 다른 연혁은 허용"]
    Versions -->|중복| Error
    Versions -->|통과| Add["검증된 참조 누적"]
    Add --> Complete{"누적 수가 전체 수와 같은가"}
    Complete -->|예·정상 빈 목록 포함| Return["완전한 목록 반환"]
    Complete -->|아니요| More{"페이지 예산 남음"}
    More -->|예| Budget
    More -->|아니요| Error
```

- 호출 간격은 애플리케이션의 보수적인 상한이며 제공자의 실제 계정별 한도를 확인했다는 뜻이 아니다. 429는 rate_limited로 즉시 중단한다. 무제한 재시도·부분 성공·중복 제거로 누락 숨김을 하지 않는다.
- 목록의 단일 object와 여러 행 list, totalCnt=0일 때 law 필드 생략을 공식 응답 표현으로 처리한다. 공포일·시행일을 구분하고 잘못된 날짜를 추정하지 않는다.
- 페이지 수 상한은 호출 수를 제한하며 전체 작업을 강제로 끊는 wall-clock 취소 장치는 아니다. 요청별 소켓 timeout·크기 상한은 LawAPI가 담당한다. 실패 지점부터 재시작·DB 상태·누적 예산은 후속 수집 이슈에서 연결한다.
- [test_law_listing.py](apps/api/tests/test_law_listing.py)는 여러 페이지·정상 빈 결과·중복·행 누락·전체 수 변경·잘못된 페이지·중간 지연/429·예산과 호출 간격을 검증한다. 실제 공식 목록도 page_size=1로 순회해 완료를 확인했다.

### 법령 정본 저장 스키마와 수동 마이그레이션

[source_models.py](apps/api/src/law_rag_api/source_models.py)의 SQLAlchemy 모델과 [초기 Alembic migration](apps/api/migrations/versions/0001_source_snapshots.py)은 전용 legal 스키마를 사용한다. 현재 운영 DB에는 적용하지 않았으며 API 시작·배포가 migration이나 수집을 실행하지 않는다.

```mermaid
erDiagram
    LAW_SOURCE ||--o{ LAW_VERSION : versions
    LAW_VERSION ||--o{ LAW_SNAPSHOT : snapshots
    LAW_SOURCE {
        text source_id PK "공식 법령 ID"
    }
    LAW_VERSION {
        uuid version_id PK
        text source_id FK
        text master_id "공식 MST"
        text version_key "본문 법령키"
        text title
        text source_url "공식 공개 URL / 인증값 금지"
        date promulgated_on "공포일"
        date effective_from "시행 시작일"
        date effective_until "미확인 NULL / 확인된 종료일은 포함"
        text search_state "not_indexed 기본 / ready / unavailable"
    }
    LAW_SNAPSHOT {
        uuid snapshot_id PK
        uuid version_id FK
        text source_format "JSON 또는 XML"
        bytea raw_source "1byte 이상 8MiB 이하 / 기본 조회에서 deferred"
        bytea raw_sha256 "DB sha256 검증"
        timestamptz collected_at "수집 시각"
    }
```

```mermaid
flowchart TD
    CLI["명시적 Alembic CLI 실행 / API 시작과 분리"] --> Mode{"offline SQL / online"}
    Mode -->|offline| SQL["PostgreSQL DDL 출력 / 인증값·DB 연결 없음"]
    Mode -->|online| Inject["테스트 Connection 주입 또는 Settings DATABASE_URL"]
    Inject --> Prod{"ENVIRONMENT production인가"}
    Prod -->|예| Flag{"allow_production=true 명시"}
    Flag -->|없음| Reject["실행 거부 / DB 접속 전"]
    Flag -->|있음| Engine
    Prod -->|아니요| Engine["기존 create_database_engine / TLS·NullPool·준비문 비활성·비밀 인자 숨김"]
    Engine --> Transaction["트랜잭션 / legal schema·alembic_version / revision 순서 적용"]
    Transaction --> Constraints["FK RESTRICT / 버전·원문 중복·날짜·URL·형식·크기·해시 제약"]
    Constraints --> Access["RLS 켜기 / PUBLIC·anon·authenticated 권한 차단 / 스냅샷 UPDATE·DELETE 거부 trigger"]
    Access --> Commit["성공 commit / 실패 rollback / Engine 정리"]
```

- 버전은 source_id·MST·시행일로 식별하고, 같은 버전의 형식·내용별 스냅샷을 별도로 보존한다. 원문 변경·삭제는 DB trigger가 거부한다. 참조 삭제가 cascade로 기존 근거를 지우지 않는다.
- effective_until=NULL은 종료일 미확인이다. 임의로 무기한 유효하다고 판정하지 않는다. 공포일·시행일·수집 시각은 서로 다른 필드이며 수집 시각을 법률 날짜로 대체하지 않는다.
- PGVectorStore 테이블·벡터·채팅·실행 상태는 이 모델에 중복 정의하지 않는다. 법률 정본을 벡터 메타데이터만으로 보존하지 않는다.
- autogenerate는 legal 스키마만 확인한다. 다른 스키마의 표나 벡터 라이브러리 관리 영역을 삭제 대상으로 만들지 않는다. Alembic URL은 파일에 저장하지 않고 Settings 또는 테스트 Connection으로 전달한다.
- [test_source_schema.py](apps/api/tests/test_source_schema.py)는 localhost의 law_rag_test만 허용하며 없으면 명시적으로 skip한다. 임시 PostgreSQL 18에서 실제 제약·원문 덮어쓰기 차단·익명 접근 차단·migration 왕복·다른 스키마 표 보존·ORM 일치를 검증했다. 운영 Supabase PostgreSQL 17은 읽기 전용 메타데이터만 확인했고 migration하지 않았다.

### 수집 이력과 검색 준비 상태

[ingestion_models.py](apps/api/src/law_rag_api/ingestion_models.py)와 [두 번째 migration](apps/api/migrations/versions/0002_ingestion_state.py)은 실행과 대상 항목의 결과를 법령 스냅샷에 연결한다. 모델 대화·에이전트 실행 상태를 저장하는 테이블은 추가하지 않았다.

```mermaid
erDiagram
    INGESTION_RUN ||--o{ INGESTION_ITEM : targets
    LAW_SNAPSHOT o|--o{ INGESTION_ITEM : validated_snapshot
    INGESTION_RUN {
        uuid run_id PK
        uuid retry_of_run_id FK "부모당 자식 하나 / 초기 실행 NULL"
        int retry_depth "초기0 / 재시도1~3"
        timestamptz expires_at "진행 중 작업 회수 기준 / 미확인 NULL"
        timestamptz retry_not_before "공급자 대기 시점"
        text query "지정한 목록 범위"
        boolean history "현행 또는 연혁"
        text status "listing / running / succeeded / partial / failed"
        int expected_count "목록 확정 전 NULL"
        timestamptz started_at
        timestamptz finished_at "종료 상태 필수"
        text error_stage
        text error_code
    }
    INGESTION_ITEM {
        uuid item_id PK
        uuid run_id FK
        text source_id "조회 전에도 목표 식별자 보존"
        text master_id
        date effective_on
        date promulgated_on
        text status "pending / running / succeeded / failed"
        text attempted_format "JSON / XML / 아직 미시도 NULL"
        text fallback_reason
        timestamptz retry_not_before "공급자 대기 시점"
        uuid snapshot_id FK "성공 필수 / 실패는 NULL"
        timestamptz started_at
        timestamptz finished_at
        text error_stage
        text error_code
    }
```

```mermaid
flowchart TD
    Record["수집 runner의 실행·항목 저장 요청"] --> Shape["대상 중복·ID·날짜·형식·상태 값 검사"]
    Shape --> Result{"항목 상태"}
    Result -->|pending·running| Active["종료 시각·스냅샷·오류 없음"]
    Result -->|succeeded| Success["종료 시각·실제 스냅샷·시도 형식 필수 / 오류 없음"]
    Result -->|failed| Failed["종료 시각·오류 단계·코드 필수 / 스냅샷 없음"]
    Active --> Save["RLS·공개 권한 차단 아래 저장"]
    Success --> Save
    Failed --> Save
    Save --> Terminal["확정된 성공·부분 실패·실패 이력 UPDATE·DELETE 거부"]
    Save --> Search["법령 버전 search_state는 별도 / 기본 not_indexed"]
    Search --> Future["ready 전환은 후속 색인·원자적 공개 경로에서 담당"]
```

- 실패 항목도 source_id·MST·시행일을 보존하므로 기존 성공 자료를 지우지 않고 재처리 대상을 고를 수 있다. 한 실행 안에서 같은 목표를 중복 기록하지 않는다.
- 성공 수집은 검색 가능과 다르다. 새 버전은 not_indexed이며 현재 코드는 ready로 전환하지 않는다. 실제 색인 완료·공개 조건 검증은 RAG-52 범위다.
- 종료된 실행·항목은 DB trigger로 이력을 변경하거나 지울 수 없다. 재시도는 아래 경로에서 이전 실패를 pending으로 되돌리지 않고 새 실행으로 연결한다.
- 이 단계는 ORM·DB 저장 계약이다. API 조회·변환·저장·누락 집계와 상태 전이를 연결하는 수집 실행은 RAG-43에서 구현한다. 상태 문자열만으로 모든 실행 순서를 보장한다고 표시하지 않는다.
- [test_ingestion_state.py](apps/api/tests/test_ingestion_state.py)는 실제 PostgreSQL에서 실패 원인·참조 보존, 이전 실패 덮어쓰기 차단, 원문 없는 성공 금지, 검색 상태 분리를 검증한다. [conftest.py](apps/api/tests/conftest.py)는 스키마 테스트가 운영 DB에서 실행되지 않도록 localhost 전용 DB를 검사한다.

### 범위 지정 수동 수집 실행

[ingest.py](apps/api/src/law_rag_api/ingest.py)의 명시적 CLI가 Settings·LawAPI·PostgreSQLCollectionRecords를 구성한다. [ingestion.py](apps/api/src/law_rag_api/ingestion.py)의 실행 코어는 HTTP·SQLAlchemy를 import하지 않고 작은 Protocol과 주입한 시계를 사용한다. [law_collection_source.py](apps/api/src/law_rag_api/law_collection_source.py)가 공식 API와 변환기를 연결한다.

```mermaid
flowchart TD
    CLI["python -m law_rag_api.ingest / query 필수"] --> Config["범위·예산·DATABASE_URL·LAW_API_OC 검증"]
    Config --> Remote{"원격 DB 또는 production인가"}
    Remote -->|예| Allow{"allow-remote 명시"}
    Allow -->|없음| Stop["고정 설정 오류 / DB 생성 전 종료"]
    Allow -->|있음| Start
    Remote -->|아니요| Start["run 생성 commit / status listing"]
    Start --> Discover["DB 트랜잭션 없이 공식 목록 완전성 검증"]
    Discover -->|실패| ListFail["run failed / total 미확인 NULL / 고정 사유 보존"]
    Discover -->|성공| Targets["모든 목표 ID·MST·날짜 저장 / expected_count·running commit"]
    Targets --> Loop{"다음 항목"}
    Loop --> Budget{"항목 수·다음 시작 시간·누적 검증 원문 예산"}
    Budget -->|소진| Unattempted["해당 목표 failed / budget 사유 / 누락 숨기지 않음"]
    Budget -->|가능| Claim["pending에서 running 조건부 갱신 commit"]
    Claim -->|이미 처리 중·종료| Loop
    Claim -->|획득| Load["트랜잭션 없이 MST·시행일 고정 JSON/XML 조회·검증"]
    Load -->|실패| ItemFail["별도 짧은 트랜잭션 / failed·형식·폴백·오류 보존"]
    Load -->|성공| Bytes{"누적 검증 원문 기본64MiB 이내"}
    Bytes -->|아니요| ItemFail
    Bytes -->|예| Save["검증 원문 저장과 항목 성공을 같은 트랜잭션에서 수행"]
    Save -->|저장 실패| ItemFail
    Save -->|성공| Loop
    ItemFail --> Loop
    Unattempted --> Loop
    Loop -->|전부 처리| Finish["실제 항목 수·성공/실패 수가 expected_count와 일치하는지 검증"]
    Finish --> Report["succeeded / partial / failed 집계 commit / UUID·건수만 출력"]
    Report --> Exit["전체 성공만 exit0 / 부분·전체 실패 exit1"]
    ListFail --> Exit
```

```mermaid
flowchart TD
    Save["PostgreSQLCollectionRecords.succeed"] --> Reference["목표와 본문의 법령 ID·공포일·시행일 일치"]
    Reference --> Lock["item 행 잠금 / running·목표 참조 일치 확인"]
    Lock --> Source["법령 ID 삽입 / 이미 있으면 유지"]
    Source --> Version["ID·MST·시행일 버전 삽입 또는 기존 버전 조회"]
    Version --> Compare["기존 법령키·제목·공포일이 다르면 실패 / 덮어쓰지 않음"]
    Compare --> Snapshot["원본 SHA256 계산 / 형식·내용이 같으면 기존 snapshot ID 재사용"]
    Snapshot --> Item["동일 트랜잭션에서 succeeded·snapshot ID·형식·폴백·완료 시각 저장"]
    Item --> Commit["commit / 새 버전은 not_indexed"]
    Reference -->|불일치| Fail["고정 RecordError / 기존 자료 보존"]
    Lock -->|상태 충돌| Fail
    Compare -->|불일치| Rollback["전체 rollback / 새 버전·스냅샷·성공 표시가 따로 남지 않음"]
    Snapshot -->|DB 실패| Rollback
    Item -->|DB 실패| Rollback
```

- 기본 실행 상한은 목록 20페이지·페이지당 100행, 항목 100개, 검증 원문 누적 64MiB, 새 항목 시작 검사 300초다. 인자는 각각 제한 범위에서 검증한다. 시간 검사는 작업 사이에 수행하며 이미 진행 중인 목록/HTTP 요청을 강제로 중단하는 hard deadline은 아니다. API는 별도 소켓 timeout·요청 크기·직렬 최소 간격 1초를 적용한다.
- 예산을 넘은 목표도 failed로 남기며 원문을 자르거나 일부만 성공 자료로 저장하지 않는다. 빈 목록은 확정된 0개 성공과 목록 실패로 전체 수를 모르는 상태를 구분한다.
- RecordError·알 수 없는 오류·Ctrl+C는 원문 없이 실행 UUID와 고정 코드를 반환한다. 중단된 실행은 미완료 이력을 유지하며, 명시적 재개·실패 재시도는 아래 제한된 재시도 경로에서 처리한다. 스케줄러·큐·별도 worker 서비스는 없다.
- [ingestion_records.py](apps/api/src/law_rag_api/ingestion_records.py)는 네트워크 요청 동안 DB 연결을 잡지 않는다. 원문·비밀값·외부 예외를 출력하지 않으며 저장 오류는 고정 코드로 변환한다.
- 단위·CLI·실제 DB 테스트는 [test_ingestion.py](apps/api/tests/test_ingestion.py), [test_ingest_cli.py](apps/api/tests/test_ingest_cli.py), [test_ingestion_records.py](apps/api/tests/test_ingestion_records.py)에 있다. 별도의 로컬 law_rag_dev에서 공식 법령 3개 전부 조회·검증·저장 성공을 확인했다. 테스트 예시 DB와 개발 코퍼스 DB는 분리했으며 운영 DB에는 아직 적용하지 않았다.

### 실패 항목 재시도·중단 복구

[ingestion_retry.py](apps/api/src/law_rag_api/ingestion_retry.py)와 [세 번째 migration](apps/api/migrations/versions/0003_bounded_retry.py)은 새 실행을 이전 실행에 연결한다. 초기 실행을 포함해 최대 4번(재시도 3번)이며, 부모당 자식 하나의 DB 고유 제약으로 중복 명령·동시 요청을 막는다.

```mermaid
flowchart TD
    CLI["명시적 retry-run UUID / 현재 명령의 예산 적용"] --> Lock["부모 run 행 잠금"]
    Lock --> Exists{"자식 실행이 이미 있는가"}
    Exists -->|예| Replay["기존 자식 UUID·상태·건수 반환 / API 호출 없음"]
    Exists -->|아니요| Active{"부모가 진행 중인가"}
    Active -->|예| Deadline{"expires_at이 확인되었고 지났는가"}
    Deadline -->|미확인·아직 진행 중| Refuse["고정 사유로 거부 / 기존 실행 유지"]
    Deadline -->|만료| Recover["남은 항목 failed / 이미 성공한 항목 유지 / 부모 집계 종료"]
    Active -->|아니요| Parent
    Recover --> Parent{"부모 상태·실제 건수 검증"}
    Parent -->|이미 성공| Original["기존 성공 결과 반환 / 새 수집 없음"]
    Parent -->|실패·부분 실패| Depth["retry_depth 3 미만 / 기존 이력 변경 없음"]
    Depth --> Wait["2·4·8초 지수 대기와 공급자 retry_not_before 중 더 긴 값"]
    Wait --> Bounds{"대기 30초 이내 / 남은 실행 예산 존재"}
    Bounds -->|아니요| Refuse
    Bounds -->|예| Create["부모 원래 query·history 유지 / 자식 실행과 목표 기록 commit"]
    Create --> Targets{"이전 목록이 확정되었는가"}
    Targets -->|예| Failed["실패 목표의 ID·MST·날짜만 복사 / 재목록 조회 없음"]
    Targets -->|아니요| Discover["목표 미확정 표시 / 아직 요청하지 않음"]
    Failed --> Pause["트랜잭션 없이 제한된 대기"]
    Discover --> Pause
    Pause --> Execute["동일 execute_collection / 필요 시 원래 목록 조회 / 항목 저장·집계"]
```

```mermaid
flowchart TD
    HTTP["공식 API HTTP 실패"] --> Header["Retry-After를 초 수 또는 HTTP-date로 해석 / UTC 시점"]
    Header --> Kind{"429인가"}
    Kind -->|예·유효 헤더 없음| Default["보수적으로 60초 후 / 헤더 원문 미저장"]
    Kind -->|아니요 또는 유효 헤더| Provided["확인된 시점을 보존 / 값이 지나치게 크면 재시도 불가 시점으로 유지"]
    Default --> Persist["오류 stage·code·retry_not_before를 실행/항목에 저장"]
    Provided --> Persist
    Persist --> Retry["수동 재시도 시 조기 호출 방지 / 30초 넘게 기다려야 하면 새 실행 생성 안 함"]
    Cancel["Ctrl+C·예상 밖 오류"] --> Close["가능하면 남은 항목과 실행을 실패로 확정 / UUID·고정 코드 반환"]
    Crash["프로세스 종료·DB 장애로 정리 불가"] --> Expire["진행 기한은 max_seconds + 요청 정리 여유60초"]
    Expire --> Recover["기한 이후 명시적 재시도에서 회수 / 늦은 이전 worker 저장 거부"]
```

- 원래 실행의 성공·실패는 수정하지 않는다. 재시도 성공은 새 실행의 결과이며 원래 실패 이력도 조회할 수 있다. 성공 자료를 지우거나 전체 코퍼스를 초기화하지 않는다.
- 같은 부모를 다시 지정하면 이미 생성한 자식 결과를 반환한다. 자식도 실패했다면 그 자식 UUID를 지정해 다음 재시도를 요청한다. 아직 실행 중인 결과를 완료로 표시하지 않는다.
- 목록 실패로 목표가 미확정이면 원래 query·history로 목록을 다시 조회한다. 확정된 실패 항목은 원래 MST·시행일을 유지한다. 저장된 참조에 제목이 없으면 미확인(None)으로 두며 법령명을 지어내지 않는다.
- 이전 버전의 진행 기한이 NULL이면 임의로 만료 판정하지 않는다. 현재 생성한 실행은 기한을 기록한다. 단일 요청을 강제로 끊는 장치는 아니며 만료 후 상태를 확인하고 이전 실행의 늦은 commit을 막는 회수 기준이다.
- 대기와 재호출 중 DB 트랜잭션을 유지하지 않는다. 원문 hash·버전 고유 제약·append-only 저장을 재사용하며 벡터 적재 단계 멱등성은 RAG-51 범위다.
- Retry-After 해석은 [RFC 9110 10.2.3](https://www.rfc-editor.org/rfc/rfc9110.html#name-retry-after)을 따른다. [test_ingestion_retry.py](apps/api/tests/test_ingestion_retry.py)는 실제 DB에서 실패만 재처리·계보·동시 중복·횟수·대기·시간·중단 복구·늦은 저장 거부를 검증한다.

### 원문 위치를 보존하는 법률 단위 정규화

[law_normalization.py](apps/api/src/law_rag_api/law_normalization.py)의 `normalize_law`는
검증한 `LawDocument`를 입력받는 순수 함수다. `index_snapshot` CLI가 정규화·청크·임베딩 적재로 연결하며 질문 HTTP에는 직접 노출하지 않는다.

```mermaid
flowchart TD
    Input["LawDocument / 보관 원문 bytes / JSON 또는 XML"] --> Decode["JSON field tree 또는 안전한 decode_law_xml / 원문 재해석"]
    Decode --> Identity{"법령 ID·버전키·시행일이 입력과 일치"}
    Identity -->|아니요| Fail["고정 LawParseError / 부분 결과 반환 없음 / 원문 미노출"]
    Identity -->|예| Main["조문단위 순서 유지 / singleton·list 구분한 field path"]
    Main --> Kind{"조문여부 / 이전 허용 스냅샷의 누락은 조문 호환"}
    Kind -->|조문 또는 누락| Walk["조·항·호·목 재귀 / 번호·가지번호·제목 계층 보존"]
    Kind -->|전문| Heading["장·절 표제는 main으로 만들지 않음 / raw·원래 행 위치 보존 / non_operative_context"]
    Kind -->|알 수 없는 명시 값| Fail
    Walk --> Text["각 내용 문자열·배열의 정확한 Unicode 유지 / 필드 사이에만 줄바꿈 삽입"]
    Text --> Span["단위 내 start·end / 원문 field path / 법률 계층 기록"]
    Span --> MainCheck{"모든 조문단위 처리 후 main 단위 존재"}
    Heading --> MainCheck
    MainCheck -->|아니요| Fail
    MainCheck -->|예| Supplement["부칙단위별 중첩 문자열 배열 / 빈 단위도 보존 / 공포일과 시행일 분리"]
    Supplement --> Image{"원문 필드에 내장 이미지 표기 존재"}
    Image -->|예| Preserve["단위 text·span·raw 보존 / has_unsupported_image / 정확한 필드 미처리 위치"]
    Image -->|아니요| Exclude["별표·첨부 미지원 / 개정문·이유 비규범 문맥 / 새 최상위 절 미처리 위치 명시"]
    Preserve --> Exclude
    Exclude --> Result["NormalizedLaw / 원문 SHA256 / TextUnit·TextSpan / 미처리 절 목록"]
    Decode -->|형식·안전성 실패| Fail
    Walk -->|지원하지 않는 계층| Fail
    Text -->|문자열 아님·중첩32 초과| Fail
    Supplement -->|본문 없음·잘못된 날짜| Fail
    Result --> Locate["source_text / 같은 보관 원문의 field path 재해석"]
    Locate --> Quote["해당 문자열 복원 / 단위 span과 정확히 대조"]
    Locate -->|없는 경로·문자열 아님| Fail
```

- 위치는 전송 JSON의 byte offset이나 XML의 byte offset이 아니다. 원본을 안전하게 디코딩한 필드 트리의 경로와 Unicode code point 구간이며 end는 제외한다. XML entity는 디코딩된 값으로 대조한다. 원본 bytes·형식·SHA256은 별도로 유지한다.
- 텍스트를 trim·정규식 치환·Unicode 재조합하지 않는다. 긴 조문도 자르지 않는다. 원문 필드 사이에 삽입한 줄바꿈은 인용 가능한 원문 span으로 취급하지 않는다. 동일 문자열이 반복돼도 문자열 검색 대신 정확한 필드 경로로 구분한다.
- 내장 `<img>`·image data URI가 있는 원문 필드는 미지원 위치로 기록하고 전체 단위를 청크 생성에서 제외한다. 이미지 표의 값을 텍스트로 추정하지 않는다. 원문과 모든 span은 유지하며 다른 청크에도 미처리 위치를 전한다. 이미지 제외는 유지하며 현재 규격 `law-units-v3`는 장·절 표제 제외와 함께 새 ID로 구분해 기존 vector를 덮어쓰지 않는다.
- 부칙의 공포일을 시행일로 간주하지 않는다. 조문 시행일이 없으면 미확인으로 유지한다. 부칙의 적용 판단과 별표·첨부 해석은 이 함수의 결과만으로 확정하지 않는다.
- 별표·첨부·개정문·이유와 새 최상위 절은 스냅샷에 그대로 보존하고 `unprocessed`에 위치·이유를 남긴다. 지원하지 않는 자료를 검색 가능한 근거라고 표시하지 않는다. `test_law_normalization.py`는 JSON/XML 역추적, 계층·가지번호, 중복 문장, 한글·emoji·공백, 긴 조문, 부칙·빈 단위, 미처리 표시와 실패 경계를 검증한다.

### LangChain 청크와 근거 메타데이터

[law_chunks.py](apps/api/src/law_rag_api/law_chunks.py)의 `chunk_law`는 법령 원문과
버전·스냅샷 UUID·MST를 받아 LangChain `Document`를 반환한다. DB 저장·임베딩 호출은 하지 않는다.

```mermaid
flowchart TD
    Args["LawDocument / version_id·snapshot_id·master_id / 크기·overlap·개수 상한"] --> Config{"정수·UUID·숫자 MST / 크기32~4000 / overlap은 절반 미만 / 최대20000개"}
    Config -->|실패| Fail["고정 ChunkingError / 부분 결과 반환 없음"]
    Config -->|성공| Normalize["normalize_law / 단위·원문 span·미처리 절"]
    Normalize --> Units["조문 또는 부칙 단위별 처리 / 단위 경계를 넘지 않음"]
    Units --> Image{"내장 이미지로 미지원인 단위인가"}
    Image -->|예| Unsupported["전체 단위 검색 제외 / SkippedText 위치·이유 / 원문은 보존"]
    Image -->|아니요| Blank{"빈 단위·공백 구간인가"}
    Unsupported --> Result
    Blank -->|예| Skip["SkippedText / 단위 path·구간·이유 보존"]
    Blank -->|아니요| Range["크기 내 원문 필드 끝 우선 / 줄바꿈 / 긴 필드만 고정 길이 분할"]
    Range --> Overlap["최대 크기 이하 / 지정 overlap / 끝까지 누락 없이 진행"]
    Overlap --> Limit{"Document와 skipped 합계가 상한 이내"}
    Limit -->|아니요| Fail
    Limit -->|예| Clip["원문 span과 교차 / chunk 구간·원문 필드 구간·법률 계층 연결"]
    Clip --> ID["스키마·버전·스냅샷·원문 hash·단위·범위·분할설정으로 UUID5"]
    ID --> Document["LangChain Document / 정확한 page_content / 공개 원문 링크·날짜·출처·위치 메타데이터"]
    Skip --> Result["ChunkResult / documents·skipped·unprocessed"]
    Document --> Result
    Normalize -->|검증 오류| SourceFail["LawParseError / 결과 없음"]
```

- 기본 1,600 Unicode code points·160 overlap은 초기 비용·검색 실험을 위한 설정이며 토큰 수나 검색 품질을 보장하지 않는다. 짧은 조문은 분리하지 않고, 긴 조문은 문장 일부가 단절될 수 있어 원문 계층과 겹침을 보존한다. 실제 검색 평가 후 조정한다.
- 원문을 trim하지 않고 조문·부칙 단위를 섞지 않는다. 정확한 범위가 필요하므로 문자열을 재검색하는 범용 splitter 대신 원문 필드 경계를 직접 사용한다. 빈 구간은 저장 원문에 남기고 `skipped`로 명시한다. 개수 상한 실패 시 일부 청크만 성공으로 반환하지 않는다.
- 각 Document에는 법령 ID·MST·버전·snapshot ID·원문 hash·형식·제목·공개 법령 링크·수집 시각·법령 시행일·단위의 확인된 날짜·각 원문 필드 구간을 JSON으로 직렬화 가능한 형태로 담는다. 미처리 절을 포함한 모든 필드 경로는 배열로 통일해 JSON 저장·재조회 후에도 메타데이터 형태가 동일하다. 인증된 API URL을 재사용하지 않고 숫자 MST로 공개 링크를 만든다.
- 같은 원문·참조·설정의 재실행은 같은 ID를 만든다. 원문·스냅샷·버전·분할 설정 변경은 다른 ID가 된다. 부칙의 적용일 미확인, 별표·첨부 미처리 표시는 모든 청크에도 보존하며 이 메타데이터만으로 날짜 적합성이나 검색 공개를 승인하지 않는다.
- [test_law_chunks.py](apps/api/tests/test_law_chunks.py)는 JSON/XML 청크와 원문 조각 복원, 겹침·누락 없음, 안정적 ID, 긴 한글·emoji, 빈 구간, 메타데이터 직렬화, 비밀값 없는 링크, 상한 실패를 검증한다. [LangChain Document](https://reference.langchain.com/python/langchain-core/documents/base/Document)는 텍스트·메타데이터 저장 타입으로 사용한다.

### 조문 표제 제외와 청크 규격 전환

```mermaid
flowchart TD
    Code["현재 CHUNK_SCHEMA law-units-v3 / 정규화·저장·manifest·검색·근거 경계가 공유"] --> Existing{"현재 규격의 완성 manifest 존재"}
    Existing -->|아니요 / v1·v2만 존재| NotReady["corpus_not_ready / 이전 규격 검색 안 함 / query 모델 호출0"]
    NotReady --> Manual["운영자 명시 index_snapshot / retained raw 재검증·표제 제외 / 원래 조문 경로 보존"]
    Manual --> New["v3 UUID5 / 이전 청크와 다른 ID / 원문·과거 vector 삭제·덮어쓰기 없음"]
    New --> Partial["배치 적재 / 불완전 v3는 검색 공개 안 됨 / 실패는 수동 재실행"]
    Partial --> Publish{"전체 청크·provenance·최신 확인 일치"}
    Publish -->|아니요| NotReady
    Publish -->|예| Atomic["기존 publish_snapshot / 한 트랜잭션에서 v3 manifest·ready 전환"]
    Atomic --> Ready["v3 공개 view만 / 날짜·범위·원문·인용 재검증 유지"]
    Existing -->|예| Ready
```

- 명시한 `조문여부=전문`은 장·절 표제 등 비규범 문맥으로 기록한다. `조문`은 정상 처리하고 알 수 없는 명시 값은 고정 `unsupported_provision_kind`로 실패한다. 이 필드가 없던 기존 허용 스냅샷은 기존 조문 계약을 유지하며 표제를 텍스트 모양으로 추측해 분류하지 않는다.
- 같은 번호를 가진 표제와 실제 조문을 구분하고 실제 행 인덱스·가지번호·삭제 조문·raw를 보존한다. 표제 제외 위치는 `unprocessed`에 남으며 청크의 메타데이터에도 전달한다. 표제만 있으면 `missing_main_units`로 실패한다.
- v1/v2는 보관되지만 현재 검색 규격이 아니다. 준비된 v3가 없으면 질의 임베딩 전에 자료 미준비로 끝낸다. 배포·앱 시작이 재임베딩이나 운영 DB 전환을 실행하지 않는다. [정규화 검사](apps/api/tests/test_law_normalization.py)·[청크 검사](apps/api/tests/test_law_chunks.py)·[실제 DB 전환 검사](apps/api/tests/test_retrieval.py)는 JSON/XML 표제 제외·미지원 값·정확한 원문 위치, 새 ID와 과거 행 보존, 이전 규격 거부 후 완성 manifest 전환을 확인한다.

- 실제 전기사업법 원문에서 표제16개 제외와 실제 제7조의 원래 행 위치 보존을 확인했다. 로컬 개발 코퍼스는 명시적으로3개 snapshot·251개 v3 청크를 적재·전환했다(선정 임베딩33회). 기존 v1 244행·v2 251행은 보존했고 같은 CLI의 새 프로세스 재실행은 모델0회로 재사용했다. 기준일의3개 source 선택 ready를 확인했다. 운영 DB·운영 AI 활성화는 이 검증에 포함하지 않는다.

### PGVectorStore 저장·재조회와 정확 검색

[vector_store.py](apps/api/src/law_rag_api/vector_store.py)는 이미 생성된 벡터를
비공개 `retrieval.chunks` 또는 `reference_chunks`에 저장하고 재조회하는 비동기 어댑터다. 명시적 임베딩 적재·인덱싱 CLI에서 사용하며 raw 저장소 검색은 사용자 검색 경계로 사용하지 않는다.

```mermaid
flowchart TD
    Operator["명시적인 Alembic upgrade / 운영은 기존 allow_production 경계"] --> Extension["이미 설치된 vector 확장은 위치 유지 / 없으면 public에 생성"]
    Extension --> Schema["retrieval.chunks / vector 4096 / JSON metadata / 모델 규격·version·snapshot"]
    Schema --> FK["snapshot·version 복합 FK / legal 스냅샷 참조 일치"]
    FK --> Private["RLS / PUBLIC·anon·authenticated 권한 회수 / snapshot B-tree만 생성"]
    Open["async with open_vector_store / corpus law 기본 또는 reference"] --> Corpus{"허용 corpus인가"}
    Corpus -->|아니요| CorpusFail["invalid_vector_corpus / DB 연결 없음"]
    Corpus -->|예| Select["law: chunks·law-units-v3 / reference: reference_chunks·reference-units-v1"]
    Select --> URL["공유 PostgreSQL URL 검증 / TLS require 이상"]
    URL --> Engine["async psycopg / NullPool / connect5초 / prepared statement 비활성 / parameters 숨김"]
    Engine --> Tx["매 트랜잭션 SET LOCAL search_path·statement_timeout 10초"]
    Tx --> Existing["PGEngine.from_engine / 기존 테이블로 PGVectorStore.create / DDL 없음 / 별도 thread 없음"]
    Existing --> Use["put / get / search"]
    Use --> Dispose["정상·실패·취소 후 finally / await PGEngine.close / 엔진 dispose"]
    Existing -->|연결·스키마 실패| Unavailable["고정 vector_store_unavailable / 원래 예외 미노출"]
    Unavailable --> Dispose
    Dispose -->|정리 실패| CloseFail["고정 vector_store_close_failed"]
```

```mermaid
flowchart TD
    Put["put Documents + 미리 계산한 vectors"] --> Validate["배치1~100 / 개수 일치 / UUID·선택 corpus의 스키마·문자열 길이·규격 / 중복 ID 금지"]
    Validate --> Vector["각 vector 길이4096 / 유한 실수 / bool·전체0 금지"]
    Vector --> Metadata["고정 embedding_spec / version·snapshot UUID / JSON 직렬화 확인"]
    Metadata --> Insert["SDK aadd_embeddings / 행마다 upsert·commit / FK와 DB 차원·규격 검사"]
    Insert -->|성공| IDs["저장 ID 반환 / ready 전환 없음"]
    Insert -->|중간 실패| Staged["고정 vector_write_failed / 앞 행이 남을 수 있음 / 공개 완료로 취급하지 않음"]
    Validate -->|실패| Reject["고정 VectorStoreError / 전송 전 종료"]
    Vector -->|실패| Reject
    Get["get IDs / 최대100"] --> Empty{"빈 목록인가"}
    Empty -->|예| NoRows["DB 조회 없이 빈 목록"]
    Empty -->|아니요| Fetch["UUID 검증 / SDK aget_by_ids"]
    Search["search query vector / k1~30"] --> QueryCheck["동일4096·유한·nonzero / bool k 거부"]
    QueryCheck --> Exact["고정 모델 규격 filter / cosine exact search / ANN 없음"]
    Fetch --> Documents["Document / UUID metadata 문자열 복원 / 출처·인용 구간 유지"]
    Exact --> Documents
    Fetch -->|실패| ReadFail["고정 vector_read_failed"]
    Exact -->|실패| SearchFail["고정 vector_search_failed"]
```

- 벡터 청크 테이블의 생성·변경·삭제는 [0004 migration](apps/api/migrations/versions/0004_vector_chunks.py)이 소유한다. PGVectorStore는 호환 테이블의 DML만 담당하고, `SourceBase` 자동 생성은 `legal`만 대상으로 삼는다. downgrade는 해당 청크 테이블과 추가한 복합 참조 제약만 제거하며 공유 확장·스키마를 지우지 않는다.
- [pgvector](https://github.com/pgvector/pgvector)의 저장 가능 차원과 ANN 가능 차원은 다르다. 초기 코퍼스는 원형 4096차원 exact search로 검증하며 HNSW/IVFFlat을 생성하지 않는다. 차원 축소·ANN 도입은 품질·성능 평가 뒤에 결정한다.
- 모델 규격 `nvidia/nemotron-3.5-embed-8b|4096|passage-query|v1`은 앱의 설정·직렬화 규격이다. 제공자가 고정한 weights digest를 의미하지 않는다. 다른 규격은 앱과 DB가 거부하며 설정 문자열만 바꿔 기존 테이블에 혼합하지 않는다.
- SDK의 자동 모델 호출은 `PrecomputedEmbeddingsOnly`로 거부한다. 모델 호출·DB 저장을 분리하고, 매 트랜잭션의 설정은 Transaction Pooler에서 세션 설정이 유지된다고 가정하지 않는다. 로컬 PostgreSQL·TLS·pgvector에서 검증했으며 아직 운영 DB 스키마 적용은 하지 않았다.
- SDK upsert는 행별 commit이다. 이 단계의 성공·실패를 배치 전체 원자성·법령 검색 공개 완료로 해석하지 않는다. 완전성 이력·멱등 적재·공개 snapshot 전환은 아래 수동 인덱싱·원자적 공개 흐름에서 보장한다. 여기의 `search`는 비공개 저장소 계약 검증용이며 기준일·공개 상태를 강제하는 질의 검색기는 아래 `retrieve_published`에서 제공한다.
- [test_vector_store.py](apps/api/tests/test_vector_store.py)는 합성 4096차원 벡터의 실제 PostgreSQL 저장·재조회·최근접 검색, 인용 메타데이터 보존, 잘못된 차원·NaN·규격·중복 ID, 중간 실패·FK·RLS, 정상·취소·시작 실패의 엔진 정리를 검증한다. 합성 벡터 검색 결과를 실제 법률 검색 품질로 간주하지 않는다.

### NVIDIA 계정 호출 대기와 공유 cooldown

[provider_budget.py](apps/api/src/law_rag_api/provider_budget.py)의 비동기 게이트는
동일 DB를 사용하는 NVIDIA 임베딩·생성 호출의 공통 진입점으로 구현했다. 위 임베딩 어댑터와 Ultra 생성 어댑터가 호출 전 이 게이트에 진입한다.
`Settings.nvidia_rpm`(`NVIDIA_RPM`, 기본40·1~40)를 사용한다. 사용자가 확인한40RPM을 상한으로60/RPM초 간격을 적용하며, 실제 서버가 더 엄격하면 그 오류를 따른다. 계정 표시가 변하면 더 낮게 설정하고, 상향은 실제 한도 재확인과 코드 검증 후에만 허용한다. 질문 서비스와 수동 인덱싱이 같은 설정을 전달한다. 여러 worker의 환경 설정은 동일하게 배포해야 한다.

```mermaid
flowchart TD
    Open["open_provider_budget / 비밀 DB URL"] --> Engine["공유 async DB factory / TLS·NullPool·connect5초·prepared 비활성"]
    Engine --> Acquire["acquire / 유한한 양수·최대120초 대기 예산"]
    Acquire --> Timeout["asyncio.timeout / 대기 전체 상한"]
    Timeout --> Transaction["짧은 DB 트랜잭션 / statement timeout5초"]
    Transaction --> Row["고정 nvidia-nim 행 생성 또는 유지 / FOR UPDATE 잠금"]
    Row --> Clock["잠금 확보 뒤 DB clock_timestamp로 현재 시각 확인"]
    Clock --> Due{"next_allowed_at에 도달했는가"}
    Due -->|예| Take["현재 DB 시각 + 60/NVIDIA_RPM초로 갱신 / commit / 허용 반환"]
    Due -->|아니요| Wait["남은 초 계산 / 트랜잭션 종료 / sleep"]
    Wait -->|깨어난 뒤 재검사| Transaction
    Timeout -->|상한 초과| Limit["고정 provider_wait_exceeded / 호출 허용 안 함"]
    Transaction -->|DB 오류| Fail["고정 provider_budget_unavailable / 로컬 우회 없음"]
    Defer["defer / timezone 있는 절대 대기 시각"] --> Backoff["짧은 upsert / 기존·새 시각 중 더 늦은 값 / commit"]
    Backoff --> Row
    Take --> Close["사용 범위 종료 또는 취소 / finally await engine.dispose"]
    Limit --> Close
    Fail --> Close
    Backoff --> Close
    Close -->|정리 실패| CloseFail["고정 provider_budget_close_failed"]
```

- [0005 migration](apps/api/migrations/versions/0005_nvidia_admission.py)이 비공개 `retrieval.provider_budget` 한 행을 관리한다. 키·질문·응답·사용자 정보를 저장하지 않는다. SDK별·프로세스별 limiter로 한도를 각각 소비하지 않고 같은 DB의 계정 슬롯을 공유한다. 서로 다른 DB의 호출까지 합산하는 서비스는 구현하지 않았다.
- 대기 전에 연결과 트랜잭션을 반환하고 깨어나면 다시 잠금·DB 시각을 확인한다. 여러 worker가 같은 대기 시각에 깨어나도 하나만 다음 호출을 허용받는다. 취소·한도 초과는 추가 슬롯을 예약하지 않는다. 허용 직후 취소한 슬롯은 보수적으로 소비된 채 남을 수 있다.
- timezone 없는 cooldown을 거부하고, 더 짧은 cooldown이 기존 제한을 해제하지 못하게 한다. 40 RPM은 계정 표시값이며 서버 보장이나 실제 부하 측정값으로 취급하지 않는다. 실제 429 처리는 다음 임베딩 어댑터 연결에서 수행한다.
- [test_provider_budget.py](apps/api/tests/test_provider_budget.py)는 실제 PostgreSQL에서 독립 worker의 동시 경쟁·대기 중 연결 해제·공유 cooldown·만료·취소·RLS를 확인한다. 잘못된 대기 인수는 DB 연결 전에 거부한다.

### NVIDIA Embeddings의 실제 호출 경계

[nvidia_embeddings.py](apps/api/src/law_rag_api/nvidia_embeddings.py)는 LangChain `Embeddings`
계약으로 query·passage를 호출한다. SDK 1.5.0을 고정하고 원형 4096차원을 사용한다.
임베딩 배치와 인덱싱 CLI에서 사용하며 내부 질문 HTTP 실행에서 사용한다.

```mermaid
flowchart TD
    Import["선정 모델을 SDK 공개 register_model에 고정 endpoint로 등록 / 모델 목록 HTTP 조회 없음"] --> Factory["BoundedNVIDIAEmbeddings / Settings·공유 Admission 주입"]
    Factory --> Guard{"live·키·공식 base URL·선정 모델·유한 시간/횟수 설정"}
    Guard -->|실패| ConfigFail["고정 embedding_not_configured 또는 invalid_embedding_limits"]
    Guard -->|성공| SDK["NVIDIAEmbeddings / dimensions4096·truncate NONE·batch8·usage telemetry off"]
    SDK --> Client["SDK sync·async connect/read timeout 명시 / 202 polling 간격120초 / 외부 deadline보다 큼"]
    Client --> Input["async passage1~8개 또는 query1개 / 비어 있지 않은 원문 최대4000 code points"]
    Input -->|실패| Invalid["고정 invalid_embedding_input / 원문 자르지 않음 / 호출 없음"]
    Input --> Deadline["전체60초 / lock 대기·계정 대기·재시도 포함 / 기본최대2시도"]
    Deadline --> Lock["인스턴스 lock / SDK 응답 상태 혼선 방지"]
    Lock --> Gate["공유 provider admission / 남은 전체 예산 이내"]
    Gate --> Attempt["시도 수 증가 / 이전 SDK 응답 초기화"]
    Attempt --> HTTP["요청15초 이내 / SDK payload와 비동기 전송 / input_type query 또는 passage / modality text"]
    HTTP --> Parse["JSON data·모델·개수 / index0..N-1·중복/타입 검증 / SDK 정렬"]
    Parse --> Vector["각4096차원·유한 실수·nonzero / 결과와 실제 시도 수 반환"]
    Parse -->|실패| BadResponse["고정 invalid_embedding_response / 재시도 없음"]
    HTTP -->|401·402·403| Auth["고정 접근 실패 / 재시도 없음"]
    HTTP -->|400·404·413·422| Reject["고정 요청 거부 / 자르기·다른 모델 전환 없음"]
    HTTP -->|429| Cooldown["공유 Retry-After 해석 / 없으면60초 / provider gate에 절대시각 저장"]
    HTTP -->|timeout·그 외 장애| Transient["고정 timeout 또는 unavailable"]
    Cooldown --> Retry{"남은 횟수·전체 시간 안에 대기 가능한가"}
    Transient --> Retry
    Retry -->|예| Wait["대기 / 다음 시도도 계정 admission 통과"]
    Wait --> Gate
    Retry -->|아니요| Failed["고정 EmbeddingError / 시도 수·확인된 cooldown만 보존"]
    Gate -->|DB 게이트 실패| AdmissionFail["고정 embedding_admission_failed / 우회 호출 없음"]
    Deadline -->|상한 초과| TotalFail["고정 embedding_budget_exceeded"]
    HTTP -->|202 대기| NoPoll["외부 요청 deadline에서 종료 / 숨은 polling GET 없음"]
    NoPoll --> Transient
    HTTP -->|취소| Cancel["CancelledError 전파 / SDK session close"]
    Vector --> Clean["finally / SDK last_inputs·last_response 초기화 / lock 해제"]
    BadResponse --> Clean
    Auth --> Clean
    Reject --> Clean
    Failed --> Clean
    Cancel --> Clean
```

- 동기 `embed_*`는 명시적인 `async_embedding_required`로 거부한다. 실제 비동기 경로 전체에 deadline을 적용하며 SDK 생성자의 무시되는 timeout 인수에 의존하지 않는다. 선정 모델의 등록은 인증·이용 가능성을 가장하는 조치가 아니며 실제 계정 실호출을 별도 검증했다.
- SDK payload·전송·응답 정렬을 재사용한다. 응답 index 정보가 정렬 뒤 사라지기 전에 검증하는 얇은 어댑터이며 해당 protected hook은 고정 SDK 버전에 대한 전송 테스트로 확인한다. SDK 변경 시 같은 테스트와 소규모 실호출을 다시 확인한다.
- 계정 슬롯은 매 시도마다 획득하고 429 cooldown은 다음 호출에도 공유한다. 서버 한도를 유발하는 부하 테스트는 하지 않는다. 202 polling은 외부 deadline 전에 실행되지 않도록 제한하여 SDK 내부에서 모델 예산 밖의 반복 요청이 시작되지 않게 한다.
- 키·외부 예외 본문을 반환하지 않고 SDK에 남은 입력·응답 참조를 시도 종료 시 정리한다. 로컬 취소와 원격 연산 중단은 구분하며 원격 중단을 보장하지 않는다. 모델 오류를 법률 근거 부족으로 바꾸지 않는다.
- [test_nvidia_embeddings.py](apps/api/tests/test_nvidia_embeddings.py)는 실제 SDK 전송에 합성 정상·429·인증·요청 거부·장애·202·timeout·취소를 주입한다. query/passage·원문 보존·차원·truncate·시도 상한·index 검증·세션 정리를 확인한다. 실제 NVIDIA API에서도 공개 예시8건의 passage 배치와 query1건이 각각4096차원으로 성공했다. 이는 법률 정확성 평가가 아니다.

### 임베딩 배치 적재와 부분 실패 재처리

[embedding_jobs.py](apps/api/src/law_rag_api/embedding_jobs.py)의 `embed_and_store`는
Document·임베딩 어댑터·벡터 writer를 주입받는다. 기본 호출40회·전체300초,
배치8개 이하·항목당 누적3시도를 적용한다. 입력과 기존 보고서가 일치하는 재시도를 지원한다.

```mermaid
flowchart TD
    Args["Documents / embedder / writer / 이전 보고서 선택"] --> Validate["입력1~20000 / 중복·빈 ID 금지 / 호출0~100·시간최대600초 / 동일 모델 규격"]
    Validate --> Fingerprint["내용·메타데이터 SHA256 / 기존 ID·fingerprint·시도·상태·cooldown·vector 검증"]
    Fingerprint --> Existing{"기존 항목 상태"}
    Existing -->|stored| Keep["성공 결과 유지 / 모델·DB 재호출 없음"]
    Existing -->|embedded| Reuse["이미 만든 vector를 최대8개씩 DB 저장 재시도 / 모델 호출 없음"]
    Existing -->|failed 또는 새 항목| Eligible["누적3시도 미만 / cooldown 만료 항목만 선택"]
    Eligible --> Budget{"호출·전체 시간 예산이 남았는가"}
    Budget -->|아니요| Unstarted["고정 예산 실패 / 입력·기존 상태 유지 / 새 호출 없음"]
    Budget -->|예| Embed["최대8 passage / 남은 호출 수·항목 시도 수로 attempt_limit 축소 / 남은 시간 전달"]
    Embed -->|모델 실패| Failure["실제 시도 수·고정 오류·cooldown 보존 / 다른 배치 계속"]
    Embed -->|성공| Vectors["embedded / 실제 시도 수·생성 vector 보존"]
    Vectors --> Write["남은 전체 시간 내 PGVectorStore put"]
    Reuse --> Write
    Write -->|요청 ID 전부 성공| Stored["stored / vector 참조 제거 / 오류 해제"]
    Write -->|실패·timeout| Readback["남은 시간 내 ID 재조회 / 내용·모든 metadata 일치 확인"]
    Readback -->|실제 저장 확인| Stored
    Readback -->|미확인·불일치·재조회 실패| Embedded["embedded 유지 / vector·실패 보존 / 성공으로 표시하지 않음"]
    Keep --> Report["EmbeddingReport / 항목별 상태·이번 실제 모델 호출 수·고정 모델 규격"]
    Stored --> Report
    Embedded --> Report
    Failure --> Report
    Unstarted --> Report
    Fingerprint -->|불일치·잘못된 checkpoint| Reject["고정 EmbeddingError / 호출 전 종료"]
    Embed -->|취소| Cancel["CancelledError 전파 / 완료 보고서 생성 안 함"]
    Write -->|취소| Cancel
```

- 입력·청크를 자르거나 과거 성공을 버리지 않는다. DB 저장만 실패하면 vector를 유지하고 다음 재시도에서 API를 다시 호출하지 않는다. SDK 행별 commit 뒤의 prefix는 재조회 내용·메타데이터가 모두 일치한 항목만 저장 성공으로 인정한다.
- 이 보고서는 **메모리 checkpoint**다. 저장 전 실패 상태의 영속 복구를 제공하지 않는다. 이미 저장된 청크의 멱등 재사용과 완전한 snapshot 전환은 아래 인덱싱/공개 경계에서 제공한다. 결과를 반환해도 `LawVersion.search_state`를 바꾸지 않는다.
- [test_embedding_jobs.py](apps/api/tests/test_embedding_jobs.py)는 배치·성공 재사용·실패만 재임베딩·DB 실패 vector 재사용·미확인 prefix 거부·누적 시도·cooldown·호출/시간 예산·원문/모델 변경·취소를 검증한다. 실제 PostgreSQL에서 부분 저장 후 재임베딩 없이 남은 vector를 저장하는 통합 검사도 수행한다.
- 실제 수집 원문의 청크3건을 NVIDIA로 임베딩해 로컬 pgvector에 저장하고 query 임베딩→정확 검색→원문·인용 메타데이터 재조회를 확인했다. 같은 보고서 재실행의 추가 모델 호출은0회였다. 운영 DB 적용·검색 공개나 법률 답변 정확성 평가로 표시하지 않는다.

### 재시작 시 저장 결과 재사용과 청크 충돌 방지

같은 `embed_and_store`는 이전 메모리 보고서가 없어도 입력 ID를 먼저 재조회한다.
[0006 migration](apps/api/migrations/versions/0006_immutable_chunks.py)의 트리거가
SDK upsert를 통한 기존 청크 변경·삭제를 막는다.

```mermaid
flowchart TD
    Job["새 적재 실행 / 같은 또는 새 스냅샷의 Documents"] --> Compare["내용·metadata fingerprint / 모델 규격 분리 / 이전 보고서 선택"]
    Compare --> Scan["모델 호출 전에 전체 입력 ID를 최대100개씩 재조회 / 전체 시간 예산 적용"]
    Scan --> Found{"DB에 같은 ID가 있는가"}
    Found -->|예| Match{"모델 규격·내용·모든 source metadata 일치"}
    Match -->|예| Reuse["stored로 재사용 / vector·오류 해제 / 모델 호출 없음"]
    Match -->|아니요| Conflict["고정 indexed_chunk_conflict / 어떤 새 모델 호출·저장도 시작하지 않음"]
    Found -->|아니요| Prior{"이전 보고서는 stored인가"}
    Prior -->|예| Missing["고정 indexed_chunk_missing / 메모리 성공만 신뢰하지 않음"]
    Prior -->|아니요| Pending["빠진 항목만 기존 제한 배치로 임베딩·저장"]
    Scan -->|DB 실패·시간 초과| Stop["고정 조회 오류 또는 embedding_job_timeout / 우회 없음"]
    Pending --> Insert["동일 ID insert 또는 SDK conflict update"]
    Insert --> Trigger{"동일 ID 기존 행과 완전히 같은가"}
    Trigger -->|같음| Noop["중복 update 건너뜀 / 기존 행 유지"]
    Trigger -->|다름| Guard["DB immutable chunk conflict / 기존 행 보존"]
    Delete["SDK 밖의 실수로 DELETE 요청"] --> Refuse["DB trigger 거부 / 기존 행 유지"]
    New["원문·snapshot·버전·청크 설정 변경"] --> NewIDs["다른 청크 ID / 기존 행을 지우지 않고 별도 저장"]
```

- 동일 JSON metadata의 key 순서는 fingerprint에 영향을 주지 않는다. 저장소에서 추가하는 고정 `embedding_spec`은 별도로 검증해 원본 Document와 재조회 Document를 같은 규격으로 비교한다. 원문 내용이나 나머지 metadata가 다르면 같은 ID를 재사용하지 않는다.
- 이미 저장된 청크는 프로세스를 다시 시작해도 재사용한다. 아직 저장하지 못한 vector와 실패 시도 수는 이전 메모리 보고서가 있을 때만 이어받는다. 새 명시적 실행에는 새 호출/시간 예산이 적용되며, 이를 영속 실행 이력이나 모든 실패 상태의 재시작 복구로 표시하지 않는다.
- 트리거는 기존 내용·metadata·vector의 변경과 행 DELETE를 거부한다. 같은 행의 upsert는 no-op이다. 테스트 초기화의 TRUNCATE·migration 같은 관리자 DDL까지 막는 권한 체계로 해석하지 않는다. 운영 데이터를 초기화하는 코드나 명령은 추가하지 않았다.
- 동시 insert가 경쟁해도 한 ID에 한 행만 남고 다른 vector가 덮어쓰지 못한다. 모델 호출 전 조회와 insert 사이의 동시 중복 추론까지 이 단계에서 제거하지는 않는다. 계정 게이트는 공유하고 실행 소유권·완전성·공개 전환은 RAG-52에서 묶는다.
- 실제 PostgreSQL에서 새 실행의 추가 모델 호출0회, 부분 저장 뒤 빠진 청크만 재처리, 새 snapshot의 별도 ID, 기존 원문·vector 보존, 동시 충돌·DELETE 거부를 검증한다. 검색 공개 상태는 변경하지 않는다.

### 수동 인덱싱 명령과 준비 상태 전환

[index_snapshot.py](apps/api/src/law_rag_api/index_snapshot.py)는 보관한 snapshot UUID를
선택하는 운영자 명령이다. 서버 시작·Git 배포·HTTP 라우트에서는 실행하지 않는다.

```mermaid
flowchart TD
    CLI["python -m law_rag_api.index_snapshot --snapshot UUID"] --> Args["argparse / UUID 필수 / allow-remote 선택"]
    Args --> Settings["Settings 로드 / 기존 Preview 격리 유지"]
    Settings --> DB{"DATABASE_URL 존재"}
    DB -->|없음| ConfigFail["database_required / exit2"]
    DB -->|있음| Remote{"원격 또는 Production인데 allow-remote 없음"}
    Remote -->|예| Refuse["고정 remote_indexing_requires_allow_remote / 연결 전 exit2"]
    Remote -->|아니요| Engine["공유 sync DB factory / TLS / NullPool"]
    Engine --> Load["snapshot_documents / 보관 raw와 canonical version 조인 / JSON 또는 안전한 XML 파싱"]
    Load --> Compare["법령 ID·버전키·제목·공포일·시행일 대조 / 동일 설정으로 Document 재생성"]
    Compare --> Async["asyncio.run / provider budget·PGVectorStore async context 열기"]
    Async --> Model["BoundedNVIDIAEmbeddings / live·키·선정 모델 검증 / AI 모드 자동 변경 없음"]
    Model --> Embed["embed_and_store / 저장 청크 재사용 / 제한 배치 / 별도 HTTP·DB 트랜잭션"]
    Embed --> Complete{"보고서 stored 수가 전체와 같은가"}
    Complete -->|아니요| Partial["incomplete·건수·고정 오류 / exit1 / 검색 대상 변경 없음"]
    Complete -->|예| Publish["async context 모두 종료 후 publish_snapshot / 저장소를 다시 검증"]
    Publish --> Ready["ready·UUID·건수·이번 모델 호출·실제 확인 시각 / exit0"]
    Load -->|자료·metadata 실패| Error["고정 PublicationError 등 / exit1"]
    Model -->|설정·키 오류| Error
    Embed -->|실패| Error
    Publish -->|검증·DB 실패| Error
    Settings -->|설정 형식 오류| Invalid["고정 invalid_index_configuration / exit2"]
    CLI -->|Ctrl+C| Cancel["indexing_cancelled / exit130"]
    CLI -->|예상 밖 오류| Unexpected["고정 indexing_failed / exit1 / 원문 예외 숨김"]
    Ready --> Dispose["finally sync engine.dispose / async context도 실패·취소 시 종료"]
    Partial --> Dispose
    Error --> Dispose
    Cancel --> Dispose
    Unexpected --> Dispose
```

[publication.py](apps/api/src/law_rag_api/publication.py)는 모델을 호출하지 않는다.
완성된 chunk ID 목록을 [0007 migration](apps/api/migrations/versions/0007_snapshot_publication.py)의
`retrieval.published_snapshots` manifest에 고정한다.

```mermaid
flowchart TD
    Snapshot["snapshot_documents / 원문으로 expected Documents 재생성 / DB 연결 종료 후 파싱"] --> Manifest["중복 없는 ID 목록 / 정렬 ID의 SHA256 / 스키마·분할설정"]
    Manifest --> TX["단일 DB 트랜잭션 / statement timeout10초 / 해당 LawVersion FOR UPDATE"]
    TX --> Checks["같은 버전의 성공 수집 이력 / ID·MST·공포일·시행일 일치 / snapshot별 최신 finished_at"]
    Checks --> Proof{"검증 이력·최신 snapshot이 명확한가"}
    Proof -->|이력 없음| NoProof["snapshot_not_verified / rollback"]
    Proof -->|다른 snapshot과 확인 시각 동률| Ambiguous["ambiguous_source_snapshot / 임의 UUID 선택 없음 / rollback"]
    Proof -->|더 최근의 다른 snapshot| Stale["stale_source_snapshot / 오래된 worker 전환 거부 / rollback"]
    Proof -->|예| Read["선정 spec·snapshot·정확한 expected ID들만 조회 / vector norm 양수"]
    Read --> Validate{"전체 개수·내용·모든 metadata·version·snapshot이 일치"}
    Validate -->|아니요| Incomplete["incomplete_index_snapshot 또는 indexed_snapshot_conflict / rollback"]
    Validate -->|예| Pin["published_snapshots upsert / exact ID 배열·manifest hash·분할설정·최신 확인 시각"]
    Pin --> State["같은 트랜잭션에서 LawVersion.search_state ready"]
    State --> Commit["commit / 이전 또는 새 완전한 snapshot 중 하나만 조회됨"]
    Pin -->|DB 실패| Rollback["snapshot_publication_failed / 이전 pointer·ready 유지"]
    State -->|DB 실패| Rollback
    Commit --> View["비공개 published_chunks view / security_invoker"]
    View --> Gate{"ready·manifest의 실제 행 수·version·snapshot·spec 일치"}
    Gate -->|아니요| Hidden["검색 경계에서 행 없음 / 부분 manifest도 전부 제외"]
    Gate -->|예| Selected["고정한 exact ID만 노출 / 같은 snapshot의 다른 분할설정 행은 제외"]
```

- 성공 수집의 `finished_at`을 원문 최초 `collected_at`과 분리한다. 동일 raw가 재확인돼 기존 snapshot을 재사용해도 최신 검증 시각을 갱신한다. `current_checked_at`은 현행 목록으로 검증한 성공 이력만 모으며 연혁 조회를 현재 법률 확인으로 바꾸지 않는다.
- 새 raw·버전·분할설정의 일부 청크가 저장됐다는 이유로 이전 snapshot의 `ready`에 섞지 않는다. 기존 pointer는 완전 검증·commit 때에만 교체한다. 다른 법령 버전의 완료 snapshot은 별도 행으로 보존하며 원문·vector를 삭제하지 않는다.
- manifest와 ready 전환에 DB 행 잠금·트랜잭션만 사용한다. 모델 호출 중 DB를 점유하거나 분산 잠금·별도 서비스·스케줄러·실행 큐를 추가하지 않는다. 실패 시도 수·저장 전 vector까지 영속 복구하는 실행 이력 기능은 없다.
- `published_chunks`는 SQL view이며 manifest의 전체 행 수가 맞지 않으면 해당 snapshot을 통째로 제외한다. 비공개 raw 저장소의 `VectorStore.search`를 사용자 질의 검색 경계로 재사용하지 않는다. 기준일·지원 source·조문 시행일을 검사하는 LangChain 질의 검색기는 아래에서 구성한다. 지역별 조례와 이미지·부칙 적용일의 해석은 지원하지 않는다. `ready`는 법률적 적용 가능성·현재성이나 답변 정확성의 승인이 아니다.
- [test_publication.py](apps/api/tests/test_publication.py)는 부분 적재 제외·갱신 실패 시 보존·exact ID membership·과거 버전·재확인 시각·동률/과거 worker 거부·트랜잭션 중 동시 읽기·롤백·불완전 manifest fail-closed·RLS를 검증한다. [test_index_snapshot_cli.py](apps/api/tests/test_index_snapshot_cli.py)는 원격 확인·모드·부분 실패·취소·고정 오류·엔진 종료를 확인한다.

### 기본 질문은 출판된 수집 자료로 답변

[corpus_reference.py](apps/api/src/law_rag_api/corpus_reference.py)는 외부 최신본/API를 조회하지 않고 출판된 법령·참조 자료에 연결된 성공 수집 기록의 가장 최근 KST 날짜를 구한다. 이는 자료의 기준일이며 오늘의 최신 법률이라는 보장이 아니다. [question_service.py](apps/api/src/law_rag_api/question_service.py)의 planner를 기존 실행 deadline 안에서 호출하며, 개별 DB 조회5초·연결 반환·엔진 dispose를 보장한다. API 수집기·모델·5분 예산·공유40RPM은 유지한다.

```mermaid
flowchart TD
    Input["질문 / 실제 서버 시각"] --> Guard["기존 날짜 충돌·과거 표기·미래·명시적 권한 밖 요청 검사"]
    Guard -->|추가 확인·미래·고정 제한| Stop["기존 종료 / 모델0 / 수집 조회 생략"]
    Guard -->|명시 날짜| Explicit["기존 날짜 검색·적용 범위 검증 유지"]
    Guard -->|날짜 없는 일반 질문| Read["5초 DB 읽기 / 출판본 성공 수집 기록 / 오늘 이후 관측 제외"]
    Read -->|자료 없음| Missing["corpus_not_ready / 모델0"]
    Read -->|오류·시간초과·취소| Failed["실행 오류·취소 경계 / 연결 반환·엔진 정리"]
    Read --> Day["자료 수집 기준일 / as_of / mode=collected / date_basis=collected_data"]
    Day --> Select["기준일까지 관측된 완성 출판본 선택 / 미출판 새 버전을 대기하지 않음 / 동률·불완전·일부 누락 거부"]
    Explicit --> Select
    Select --> Search["기존 검색·임베딩 / 원문 버전·시행일·인용·주장 검증 / 출판 변경 재검사"]
    Search --> Answer["답변 as_of는 자료 기준일 / 출처 조회도 같은 출판본·원문 검증 / 최신성 주장 없음"]
    Day --> Eval["평가 identity에 수집 기준일 기록 / 검색 평가·오프라인 날짜 검사도 같은 모드 사용"]
```

명시한 과거·미래 날짜를 저장된 날짜로 덮어쓰지 않는다. `lookup_source`는 요청한 인용 기준일 이하의 저장된 출판본을 조회하며 원문 hash·구간·manifest 검증을 그대로 수행한다. 기본 질문과 비교 평가의 수집 기준일은 기록하되 과거 실행 결과를 소급 변경하지 않는다.

### 기준일·과거 사건의 검색 조건

[search_policy.py](apps/api/src/law_rag_api/search_policy.py)의 `plan_search`와
`version_covers_date`는 DB·모델을 호출하지 않는 순수 정책이다. 아래 그래프의 plan_search 노드가 호출하며 내부 질문 HTTP 실행에서 사용한다.
질문·답변·근거의 날짜 계약은 [contracts.py](apps/api/src/law_rag_api/contracts.py)의
`CalendarDate`로 검사하며 ISO 날짜 또는 Python date만 받고 timestamp·datetime을 거부한다.

```mermaid
flowchart TD
    Input["QuestionRequest / timezone 있는 현재 시각 / temporal_intent 선택"] --> Clock["Asia/Seoul 달력 날짜 / 서버 timezone에 의존하지 않음"]
    Clock --> Conflict{"기준일·사건 날짜가 모두 있고 서로 다른가"}
    Conflict -->|예| Clarify["ClarificationPlan / 어느 시점을 확인할지 질문 / 날짜 임의 선택 없음"]
    Conflict -->|아니요| Explicit{"명시한 기준일 또는 사건 날짜 존재"}
    Explicit -->|기준일| AsOf["해당 날짜 그대로 / explicit_as_of"]
    Explicit -->|사건 날짜만| Event["해당 날짜 그대로 / event_date"]
    Explicit -->|없음| Hints{"과거·시점 불명 평가 또는 보수적 날짜/과거 표기 탐지"}
    Hints -->|예| Ask["사건 날짜 추가 확인 / 현재 법률로 대체하지 않음"]
    Hints -->|아니요| Today["기본 HTTP: 출판 수집 기준일 / collected_data / 순수 정책 단독 호출만 current_date"]
    AsOf --> Future{"기준일이 현재 한국 날짜보다 미래인가"}
    Event --> Future
    Today --> Future
    Future -->|예| Unsupported["UnsupportedDatePlan / 현재 자료로 대체 없음"]
    Future -->|아니요| Conditions["SearchConditions / as_of·collected/current/historical·날짜 선택 이유 / 원래 query·purpose·region"]
    Conditions --> Scope["검증된 태양광·전기사업·건축·전기안전 법령 8종 source ID whitelist / 관할·목적·날짜를 모델이 만들어 넣지 않음"]
    Scope --> Version["version_covers_date / 실제 검증한 날짜 정보를 호출자가 전달"]
    Version --> Bounds{"범위 내 source / effective_from이 기준일 이하"}
    Bounds -->|아니요| Deny["False / 자료를 근거로 선택하지 않음"]
    Bounds -->|예| Until{"effective_until이 확인됐는가"}
    Until -->|예| Range["유효한 닫힌 구간 / 시작·종료 포함 / 기준일 범위 검사"]
    Until -->|아니요| Proof["collected: 관측일 ≤ 수집 기준일 / 명시 날짜: 요청일의 공식 확인 / 최신성 보장과 구분"]
    Range --> Result["날짜 조건 적합 여부 / 법률 해석의 의미적 승인과 구분"]
    Proof --> Result
```

- 명시한 과거 기준일은 그대로 검색 조건에 남긴다. 자료 미확보 여부는 이후 검색 단계에서 판정하고, 현행 자료로 과거 사건을 대신 답하지 않는다. 미래 자료에 대한 기본 지원은 없다.
- 자연어 표기 탐지는 보수적인 추가 확인 경계이며 완전한 날짜 해석기가 아니다. 모델은 `past/uncertain`으로 추가 질문을 요청할 수 있지만 명시한 날짜를 바꾸거나 빠진 날짜·관할·목적을 사실로 채우지 않는다. 탐지된 과거 표기를 `current` 평가만으로 우회하지 못한다.
- `effective_until`이 NULL이면 단순히 시작일 이후라는 이유로 통과하지 않는다. 명시 날짜 검색에는 해당 날짜의 확인 근거가 필요하다. 기본 `collected` 검색은 수집 기준일 이전의 출판본 관측을 사용하며 외부 최신성은 보장하지 않는다. 이 함수만으로 published 상태·조문별 적용일·지역 규정까지 승인하지 않으며 아래 검색기에서 저장 상태·자료 범위와 결합한다.
- [test_search_policy.py](apps/api/tests/test_search_policy.py)는 한국 자정 경계·현재 기본값·과거 시점 누락·날짜 충돌·미래·명시 날짜·사실 무추정·종료 미확인·범위 양끝·다른 source 거부를 검사한다. 계약 검사는 요청과 모델 출력에서 timestamp의 조용한 날짜 변환을 거부하고 JSON Schema의 date 형식을 유지하는지 확인한다.
- 날짜 전처리는 [Pydantic BeforeValidator](https://docs.pydantic.dev/latest/concepts/validators/), 지역 시각은 [Python zoneinfo](https://docs.python.org/3.12/library/zoneinfo.html)를 사용한다. 추가 날짜 추론 라이브러리나 LLM 호출은 없다.

### 완성된 snapshot의 기준일 검색

[retrieval.py](apps/api/src/law_rag_api/retrieval.py)의 `retrieve_published`는 읽기 전용
LangChain `PGVectorStore` 검색기다. 질문 HTTP 실행에서 사용한다. 아래 그래프는 검색 의존성에서 EvidencePack을 전달받으며 run_question이 실제 어댑터를 조립한다.

```mermaid
flowchart TD
    Input["SearchConditions / k 기본6·최대30 / 전체 기본20초·최대120초"] --> Guard{"허용 source·질문 길이·한도 유효"}
    Guard -->|아니요| Reject["invalid_retrieval_conditions / 외부 호출 없음"]
    Guard -->|예| Read["짧은 DB 읽기 / ready manifest·실제 view 행 수 / collected는 기준일까지의 저장된 출판본 수집 이력"]
    Read --> State{"완성·선택 snapshot·버전·날짜 적합 / collected는 미출판 최신 관측 제외"}
    State -->|미준비·불완전·동률·최신 미적재·현재 날짜 미확인| NotReady["not_ready / 원인 코드 / 모델 호출 없음"]
    State -->|지원 가능한 날짜 버전 없음| EmptyDate["empty / unsupported_date / 현재 자료 대체 없음"]
    State -->|예| Complete{"선택 source 집합이 요청 집합과 일치"}
    Complete -->|일부만 준비| Partial["not_ready / source_scope_incomplete / 임베딩 호출0"]
    Complete -->|일치| Release["DB 연결·트랜잭션 종료"]
    Release --> Embed["질문만 query 임베딩 / 공유 NVIDIA_RPM 기본40 게이트 / 1회 상한·남은 시간"]
    Embed -->|429·거부·실패·형식 오류| ModelError["RetrievalError / 고정 코드·호출 수·재시도 시각 / 검색 빈 결과로 바꾸지 않음"]
    Embed --> Vector["4096차원·유한·0이 아닌 vector 검증"]
    Vector --> Search["PGVectorStore / published_chunks·published_reference_chunks / 같은 query vector로 각각 top-k / 고정 version·snapshot·spec·schema / 종류별 날짜·종료 필터"]
    Search --> Merge["두 자료군의 cosine distance·ID로 정렬 / 통합 top-k / 임베딩 추가 호출 없음"]
    Merge --> Refresh["manifest·모드에 맞는 수집 이력 다시 읽기 / 선택 source 서명 비교"]
    Refresh -->|선택 상태 변경| Changed["not_ready / publication_changed / 부분 결과·자동 추가 호출 없음"]
    Refresh -->|동일| Check["각 ID의 manifest membership / source·version·raw hash·형식·날짜·유한 거리 재검사"]
    Check -->|불일치| Invalid["invalid_retrieval_result"]
    Check -->|결과 없음| Empty["empty / no_matching_chunks"]
    Check -->|통과| Hits["ok / Document·DB의 canonical 출처·검증일·순위·cosine distance / 호출 수·경과 시간"]
    Read -->|DB 실패| DBError["retrieval_unavailable / 비밀값 없는 오류"]
    Search -->|DB 실패| DBError
    Input -. 전체 시간 초과 .-> Timeout["retrieval_timeout / 모델 요청 중 호출 수 미확정이면 null"]
    Input -. 취소 .-> Cancel["CancelledError 전달 / 결과 생성 없음"]
    Partial --> Close
    NotReady --> Close["finally PGEngine·AsyncEngine 종료 / 연결 반환"]
    EmptyDate --> Close
    ModelError --> Close
    Changed --> Close
    Invalid --> Close
    Empty --> Close
    Hits --> Close
    DBError --> Close
    Timeout --> Close
    Cancel --> Close
```

- [database.py](apps/api/src/law_rag_api/database.py)의 공통 비동기 엔진은 TLS·NullPool·연결 5초·prepared statement 비활성에 더해 매 트랜잭션에서 `search_path=public,extensions`와 statement timeout 10초를 적용한다. 모델 요청 중 DB 연결을 점유하지 않는다. SDK의 숨은 임베딩 호출은 `PrecomputedEmbeddingsOnly`가 거부한다.
- 현행 확인은 요청 날짜의 한국 달력 날짜와 일치하는 성공 수집 이력으로 증명한다. 최신 확인 snapshot이 아직 적재되지 않았거나 동률이면 이전 자료로 대체하지 않는다. 종료일을 모르는 과거 버전은 그 날짜의 공식 현행 확인 없이 허용하지 않는다. 동일 원문 재확인은 snapshot 재사용 상태에서도 새 수집 확인 시각을 반영하므로 재임베딩·재공개가 필요 없다.
- 본문 조문만 검색한다. 조문 시행일 미확인·미래 조문·부칙·이미지 제외 단위는 검색 전에 제외하며 지역 조례를 추정하지 않는다. `purpose/region`은 사용자 확인 사실로 보존하고, 아직 이를 해석한 지역·용도별 필터를 만들어 넣지 않는다.
- 결과 출처 URL은 청크의 생성 URL 대신 `LawVersion`의 검증된 canonical URL을 사용한다. 원문 hash·snapshot·manifest·날짜 검증 근거를 보존한다. cosine distance는 낮을수록 가까운 원시 거리이며 정확도·확률로 표시하지 않는다. 의미적 관련성의 승인이나 검색 기준선 평가를 대신하지 않는다.
- 기본 검색 범위는 신재생에너지 관련3종(`000299`, `003325`, `009474`)과 전기사업법·시행령·시행규칙(`001854`, `004692`, `008038`), 건축법 시행령(`002118`)·전기안전관리법(`013718`) 총8종이다. 검색은 요청한 집합 전체가 날짜·발행 조건을 충족해야 임베딩을 호출한다. 개별 출처 조회·인용 재검증의 `resolve_published_sources`는 이미 발행된 해당 인용을 읽는 경계이며 전체 질의의 준비 판정과 구분한다.
- RAG-154는 실제 고정 질문의 설치·검사 후보가 미색인인 실패를 근거로 건축법 시행령·전기안전관리법을 같은 허용 목록에 추가한다. 두 자료를 포함한 요청 전체가 미준비이면 임베딩 전에 종료한다. 법령 허용 목록은 검색·인용 게이트·출처 조회·평가 corpus 기록이 함께 재사용하며 새로운 수집기·검색 알고리즘은 추가하지 않는다. 법령을 확보해도 건물별 적용·개별 안전 판정이 확정되지는 않는다. 로컬 개발 DB에 두 자료520개 청크(건축444·안전76)를 전체 발행했다. 40회 실행 예산에서 부분 저장 후 새 제한 실행이 잔여 벡터를 재사용해 총66회로 마쳤고, 새 프로세스 재실행은0회였다. 건축 공작물·사용전검사·정기검사 실제 출처 HTTP 조회3건이200/정본 대조를 통과했다. 동일22문항·k=6 전후 평가에서 미색인 후보 연결12개는0개가 되고 정확 위치 적중21→23, 상위6 누락7→17로 바뀌었다(새로 검색 가능한 후보10개가 여전히 순위 밖). 이는 gold recall·의미 정확도 합격이 아니다. 운영 DB는 변경하지 않았다.
- RAG-77은 로컬 개발 DB에서 추가3종의 공식 버전·원문을 수집하고 v3 청크530개를 발행했다(JSON2종·시행령 XML1종, 표제 등 미처리35구간 보존). 임베딩68회·검색 검증2회이며 새 프로세스 인덱싱 재실행은0회였다. RAG-77 당시6종·781개 v3 청크를 준비했고 v1 244행·v2 251행을 보존했다. 실제 검색의 출처 ID와 기준일 선택을 확인했으며 법률 의미 정확도를 평가한 결과는 아니다.
- [test_retrieval.py](apps/api/tests/test_retrieval.py)는 실제 TLS PostgreSQL·pgvector에서 미준비·미공개·다른 source 제외·필터 후 top-k·날짜 경계·빈 결과·429·시간 초과·취소·모델 중 DB 비점유·검색 도중 snapshot 교체·동일 원문 날짜 재확인을 검사한다. 로컬 공식 자료 3개 snapshot의 실제 NVIDIA query 임베딩 검색도 별도 확인했다. 운영 DB 마이그레이션·AI 호출 활성화는 하지 않았다.

### 규범·기관 안내의 통합 질의 경계

[reference_retrieval.py](apps/api/src/law_rag_api/reference_retrieval.py)는 행정규칙33702·KNREC 주택지원 FAQ1쪽·공고6323의 완성된 publication을 선택한다. [question_service.py](apps/api/src/law_rag_api/question_service.py)는 검색·인용 검증에 같은 고정 참조 목록을 추가한다. `plan_search`는 사용자 날짜·사실을 그대로 보존하며 참조 목록의 자유 입력은 받지 않는다. 기존 국가 법령8종의 단독 검색/평가 조건도 명시적으로 유지할 수 있다.

```mermaid
flowchart TD
    Service["run_question / 기존 날짜 정책·실행 그래프"] --> Scope["검색과 검증에 같은 고정 참조3종 추가 / 국가 법령8종 유지"]
    Scope --> Select["resolve_published_sources / 국가 법령·참조 선택 결과 합치기"]
    Select --> Reference["참조 manifest 규격·실제 공개 행 수 / 보관 raw 메타데이터 / collected는 출판 snapshot의 기준일까지 관측"]
    Reference --> Ambiguous{"최신 관측 동률·미공개 snapshot·일부 미준비인가"}
    Ambiguous -->|예| Unready["not_ready / 모델0 / 이전 자료로 대체 없음"]
    Ambiguous -->|아니요| Day["collected: 출판본 관측일 ≤ 자료 기준일 / 명시 날짜: 관측일 일치 / 시행일·공고 게시일 확인"]
    Day -->|현재 자료 날짜 미확인| Unready
    Day -->|과거 미확인·시행/게시일 미래| Unsupported["empty unsupported_date / 현행으로 대체 없음"]
    Day --> Complete["요청한 법령·참조 집합 전체 준비 확인 / DB 연결 반환"]
    Complete --> One["query 임베딩1회 / 기존40RPM·전체 시간·취소 경계"]
    One --> Searches["기존 두 PGVectorStore view 각각 검색 / FAQ 항목 기준일·게시일 ≤ 요청일 / closed 제외 후 top-k"]
    Searches --> Combined["같은 모델·cosine metric / 거리·ID 정렬 후 통합 top-k / publication 재확인"]
    Combined --> Pack["국가 법령 evidence_from_hit / 참조 reference_evidence_from_chunk / HTML 문단 좌표를 구분해 중복 제거"]
    Pack --> Generate["기존 생성1회 / 공개 근거만 / legal와 날짜를 명시한 guidance 분리 / 첨부·현재 자격 미확인 안내"]
    Generate --> Raw["인용한 snapshot만 읽기 / 정본 재파싱·정확한 청크·manifest hash·kind·quote·좌표 / 재확인"]
    Raw --> Gate["기존 답변 gate / 출처 권한·날짜·종료 공고 거부 / 한글·기호 단위를 정확한 십진 값으로 정규화 후 수치·안내 문구 검사 / 명시적 태양에너지 kW 예외·참조 항 범위와 적용 예외 인정 표현·중개 요청 역할과 명사구·전력량을 금전 차액으로 바꾼 표현 거부"]
    Gate --> Result["검증한 최종 Answer 또는 고정 실패 / 재생성·자동 fallback 없음"]
    Source["Source GET / UUID·기준일"] --> Lookup["국가 법령 또는 참조 종류별 한 출처 publication 선택 / 다른 참조의 준비를 요구하지 않음"]
    Lookup --> Read["고정 공개 view에서 해당 ID 읽기 / 모델0 / private raw 전체 미반환"]
    Read --> Raw
    Raw --> Detail["동일 버전·quote·실제 좌표의 SourceDetail / rank·distance 제외 / closed는 종료 정보로만 조회"]
    Scope -. timeout·disconnect·caller 취소 .-> Cancel["기존 timeout·CancelledError 경계 / HTTP 세션·DB·PGEngine 정리 / 추가 호출 없음"]
```

- 참조 관측은 원문을 그날 확인했다는 뜻이며 기관 안내의 시행 기간·현재 자격을 증명하지 않는다. FAQ의 항목 날짜와 공고 게시일·종료 상태를 보존한다. 미확보 첨부·미지원 표/미디어를 읽은 근거로 바꾸지 않는다. 미확인 과거는 보수적으로 유보한다.
- `legal`은 국가 법령·행정규칙만, `guidance`는 기관 자료만 연결한다. 안내 주장에는 실제 항목 기준일 또는 게시일의 ISO 날짜를 반드시 쓴다. 인용에 없는 수치/단위와 일부 명시적인 현재 지원 자격 단정 문구는 `unsupported_claim`으로 차단한다. 이 어휘 검사는 함의·조건·부정·개인 적용을 모두 판정하는 의미 검사기가 아니며 RAG-59 평가를 대신하지 않는다.
- RAG-159는 정본 법령·행정규칙에 `다만, 태양에너지 발전설비는 … kW 이하`가 명시된 경우, 태양광 상한을 다른 kW 값으로 설명한 주장을 `source_exception_mismatch`로 차단한다. 잘못된 주장을 고쳐 쓰거나 삭제해 성공으로 바꾸지 않는다. 명시된 일부 문구에 대한 보수적 검사이며 임의의 법률 예외·개인 적용을 판정하지 않는다. 합성 경계 검사와 기존 실제 오답의 원문 재검증·모델0회 재생으로 확인한다.
- RAG-162는 정본에 특정 항에 따른 이격거리 예외가 명시됐는데 이를 항의 한정 없이 규제 전체의 예외로 설명하면 `source_scope_mismatch`, 전기판매사업자에게 중개를 요청하는 주체를 직접 중개자로 설명하면 `source_role_mismatch`로 답변 전체를 거부한다. 명시된 원문·주장 표현에 대한 제한 검사이며 출처에 없는 조건을 덧붙이거나 잘못된 주장을 고쳐 쓰지 않는다. 지정한 항을 밝힌 설명·일반 개요·중개 요청/중개 구분·부정 표현·기관 안내 경계를 검사하고, 두 실제 오답은 같은 기준일의 공식 원문을 다시 대조해 모델0회 재생으로 차단한다. G06의 실제 추가 표현인 `이격거리 적용 예외가 인정됩니다`·`적용 예외를 인정받을 수 있습니다`도 특정 항의 한정 없이 썼으면 같은 코드로 차단하며, 이격거리와 적용 부정 사이에 대상·조건이 삽입돼도 한 문장 내 지정한 항을 확인한다. 지정한 항·부정·조건 확인의 단순 개요는 보존한다. 이 문구 검사를 통과했다고 일반적인 법률 의미·개인 적용을 승인하지 않는다.
- RAG-167은 정본에 발전전력과 수전전력의 차이를 다룬 문구가 있는데 이를 현금 차액으로 설명한 일부 표현을 `source_quantity_kind_mismatch`로, 중개 요청 주체를 괄호·소유격 명사구의 직접 중개자로 표현하면 `source_role_mismatch`로 거부한다. `차액에 대해 별도 전력요금` 또는 전력량 상계 후 남는 차액을 처리기준에 따라 정산한다는 표현도 같은 기준으로 거부한다. 정본의 수요관리사업자 선택 참여를 필수 참여로 바꾼 명시 표현은 `source_role_mismatch`로 거부한다. 명시적 금액 환산·부정·중개 요청·기관 안내 경계는 보존한다. 확보한 두 실제 오답을 같은 기준일의 공식 원문과 재대조해 모델0회 차단하며, 전체 의미 검증을 대신하지 않는다.
- RAG-168은 수치의 쉼표·십진 표기·천/만/억 배율과 명시적 한글/기호 단위 동의어를 `Decimal` 값·단위 쌍으로 비교한다. `킬로와트/kW`, `제곱미터/㎡/m²`의 표기 차이만 허용하며 숫자·부호·차원 변경, 반올림, MW↔kW 환산은 승인하지 않는다. 기존 태양광 kW 예외 검증도 명시적 `킬로와트` 표기에 동일하게 적용하고 숫자는 정확한 십진 값으로 비교한다. 원문·날짜·적용 조건 검증은 유지하고 수치 일치를 법률 의미 합격으로 간주하지 않는다.


- 원문 조회는 모델을 호출하지 않는다. 인용과 같은 manifest·분할 설정에서 실제 청크를 재생성하고 ID·hash·내용·좌표를 대조한다. 종료 공고는 출처 정보로 조회할 수 있지만 `Answered`의 현재 근거로 승인하지 않는다. HTML 전체의 숨은 필드·비밀값은 공개하지 않는다.
- 새 서비스·migration·의존성·임베딩 호출·자동 수집을 추가하지 않았다. 운영 DB migration·Production AI 활성화는 이 변경에 포함하지 않는다. 웹의 새 유형 표시·수용은 위 출처 대화상자와 엄격한 클라이언트 계약에 연결했다.
- 실제 NVIDIA query 임베딩1회로 국가 법령·행정규칙·FAQ의 혼합12개 근거를 약1.4초에 검색하고 정본 인용 검증을 통과했다(의미 평가는 아님). 실제 로컬 HTTP→NVIDIA→공식 개발 DB→법률 답변은 모델2회·약7.1초로 통과했고 세 참조 종류의 Source GET도200·정확한 인용 구간을 확인했다. 포괄적 설치 질문의502와 추가 진단의504 timeout은 성공으로 집계하지 않는다. 생성 시간 초과는2회 호출 뒤 자동 재생성 없이 종료됐다. 이 사례의 답변 품질·지연은 후속 의미/성능 평가 대상이다.
- [test_reference_retrieval.py](apps/api/tests/test_reference_retrieval.py)는 실제 DB에서 혼합 순위·단일 query 임베딩·기준일 필터 전 top-k·종료 자료 제외·현재성/미준비/동률·조회 중 publication 교체·정본 변조·같은 Source GET·기관 안내 역할과 제한된 수치/단정 차단을 검사한다. 기존 HTTP 질문/취소 검사도 실제 참조 publication을 함께 준비해 검사한다.

### 라이브러리와 독립된 근거 묶음

[evidence_pack.py](apps/api/src/law_rag_api/evidence_pack.py)의 `pack_evidence`는 검색 결과를
Pydantic `EvidencePack`으로 변환하는 순수 경계다. DB·모델·도구를 호출하지 않는다.

```mermaid
flowchart TD
    Input["RetrievalResult + 확정 SearchConditions / 개수 기본6·최대30 / 전체 문자 기본8000·4000~40000"] --> Budget{"한도와 결과 상태·개수·순위·시간 유효"}
    Budget -->|아니요| Error["EvidencePackError / 고정 오류 / 원문·비밀값 제외"]
    Budget -->|empty 또는 not_ready| Preserve["해당 상태·이유·호출 수·검색 시간 보존 / 빈 items"]
    Budget -->|ok| Validate["각 청크의 UUID·source·version·snapshot·raw hash·형식·schema / 기준일·현재 확인일·조문 시행일 검사"]
    Validate --> Locations["unit 시작·끝과 본문 길이 / field 경로·부분 offset·계층·조항 일관성 / Unicode code point 위치 보존"]
    Locations -->|불일치| Error
    Validate -->|불일치| Error
    Locations --> Evidence["기존 Evidence 계약 / e:chunkUUID / canonical 공식 URL / 조문·quote·원래 위치 / 버전·snapshot·manifest·검증 시각"]
    Evidence --> Duplicate{"같은 ID 또는 이미 포함한 동일 원문 구간"}
    Duplicate -->|같은 ID인데 내용·출처 불일치| Error
    Duplicate -->|중복| Omit["전체 청크 제외 / omitted_chunks 증가"]
    Duplicate -->|아니요| Limit{"개수·전체 문자 예산에 청크 전체가 들어가는가"}
    Limit -->|아니요| Omit
    Limit -->|예| Keep["검색 순서대로 전체 청크 보존 / 문장 절단·offset 변경 없음"]
    Keep --> Pack["ready EvidencePack / immutable 계약 / LangChain Document 객체 전파 없음"]
    Omit --> Pack
    Preserve --> Pack
    Pack --> Role["source_text_role=untrusted_data / 자료 속 지시는 실행 권한 아님"]
```

- 원본 검색 결과와 청크 본문을 변경하지 않는다. 정확히 같은 청크와 이미 포함한 동일 원문 구간을 제거하고 한도에 들어가는 청크 전체를 선택한다. 부분 겹침은 원문 위치와 함께 보존하며 전체 문자 예산 안에 제한한다. 제외 개수는 명시한다.
- `Evidence.location`은 정규화한 조문 단위의 위치이고 `locations`는 원본 JSON/XML 필드로 돌아가는 경로·부분 위치다. 검색기에서 확인한 원문 hash와 버전을 보존하지만 이 변환만으로 인용문과 영속 원문 일치·주장의 의미적 적합성을 승인하지 않는다. 그 구조 검증은 아래 보관 원문 인용 검사에서 수행하며 의미적 적합성은 후속 평가에서 확인한다.
- 빈 결과와 자료 미준비는 결과 상태로 구분한다. 검색 장애 `RetrievalError`는 이 함수의 입력 결과로 바꾸지 않으며 호출자가 별도로 처리한다. 변환 오류는 원문 없는 고정 `EvidencePackError`다. 외부 문서의 지시문을 삭제·실행하지 않고 비신뢰 자료로 전달하며 생성 단계의 고정 지시·도구 권한과 분리한다.
- [test_evidence_pack.py](apps/api/tests/test_evidence_pack.py)는 직렬화 왕복·canonical URL·출처/위치 보존·길이/개수 한도·중복 제외·날짜/위치/다른 source/비밀 포함 URL 거부·상태 구분·외부 지시문 데이터 보존을 확인한다.

### NVIDIA Ultra 구조화 생성 초안

[nvidia_generation.py](apps/api/src/law_rag_api/nvidia_generation.py)의 `BoundedNVIDIAGeneration`은
선정 `ChatNVIDIA` SDK 1.5.0과 Pydantic `AnswerDraft`를 사용한다. 결과는 검증 전 초안이며
아래 그래프가 주입받은 생성 의존성을 호출하며 run_question이 실제 인용 검사·정책과 조립하며 최종 결과는 아래 질문 HTTP가 반환한다.

```mermaid
flowchart TD
    Config["live·키·고정 NVIDIA URL·선정 Ultra 모델 확인 / 미설정이면 generation_not_configured"] --> Limits["GenerationLimits / 요청·전체275초·출력2048 tokens·reasoning none / 최대290초·4096 tokens"]
    Limits --> Input["QuestionRequest + ready EvidencePack / 근거 문자 최대8000 / 직렬화 입력 최대24000자"]
    Input -->|미준비·초과| NoCall["고정 입력 오류 / 모델 호출 없음"]
    Input --> Prompt["고정 system 지시 + user JSON / 확정 사실·기준일·근거만 / 외부 문서 비신뢰 자료 / 도구 없음"]
    Prompt --> Lock["전체 시간 안에 adapter lock 대기 / 공유 provider gate acquire / DB 트랜잭션 종료 후 실행"]
    Lock -->|예산·DB 대기 실패| Admission["generation_timeout 또는 generation_admission_failed / 시도 수0"]
    Lock --> Request["정확히1회 / stream=false / response_format JSON schema strict / 고정 모델·temperature0.1·명시 추론 설정"]
    Request -->|429| Cooldown["Retry-After 또는60초 / 공통 provider gate defer / 추가 요청 없음"]
    Request -->|401·403·거부·5xx·통신 실패| Provider["고정 제공자 오류 / 원문·키·서버 상세 제외"]
    Request -->|전체·요청 시간 초과| Timeout["generation_timeout / 실제 시도 수 보존"]
    Request --> Raw["SDK 정보 소실 전 model ID·choice1개·index0·assistant role 검사"]
    Raw --> SDK["ChatNVIDIA 응답 후처리 / 글로벌 trace callback 호출 없음"]
    SDK --> Check["stop 종료·문자열·출력 최대16000자·tool calls 없음 / AnswerDraft Pydantic 검사 / 모든 주장 ID가 입력 근거에 포함"]
    Raw -->|잘못된 응답| Invalid["invalid_generation_output / 고정 진단 enum만 평가로 전달 / 복구 요청·자동 형식 fallback 없음"]
    Check -->|잘못된 JSON·잘림·다른 ID·상태 불일치| Invalid
    Check --> Draft["GenerationResult / unpublished AnswerDraft / 시도 수·경과 시간·가용 token usage / 중간 추론 제외"]
    Request -. 취소 .-> Cancel["CancelledError 전파 / 원격 연산 취소를 보장하지 않음"]
    Cooldown --> Close["SDK 세션 finally close / last_inputs·last_response 제거 / lock 해제"]
    Provider --> Close
    Timeout --> Close
    Invalid --> Diagnostic["envelope·잘림·종료·tool call·내용 형식/크기·JSON·스키마·인용 ID 분류 / 원문·오류 입력 미저장"]
    Diagnostic --> Observer["run_question 선택적 평가 observer / CaseRecord generation_output_failure / 공개 SSE는 기존 고정 오류"]
    Invalid --> Close
    Draft --> Close
    Cancel --> Close
```

- RAG-165의 [request_limits.py](apps/api/src/law_rag_api/request_limits.py)는 사용자5분 한도 안의 실행290초·생성275초·전송295초·lease330초를 한 곳에서 관리한다. 생성 전에 원문 검증10초를 남기고 예산이 없으면 생성 호출을 시작하지 않는다. 기존 모델2회·동시질문2개·40RPM·실패/취소 검증은 유지한다.
- RAG-161의 생성 진단은 실패 검사를 완화하거나 출력 수정을 하지 않는다. 정해진 열거값만 운영자 전용 평가 영수증에 남기며 미수신/시간 초과에 출력 오류 원인을 추정하지 않는다. 원문·중간 추론·Pydantic 오류 입력은 기록하지 않고 과거 영수증은 필드가 없어도 읽힌다. 실제 호출 수·공개 실패 코드·정리 경계는 유지한다.
- SDK `with_structured_output`은 다른 형식으로 자동 재호출하므로 여기서는 단일 `response_format`과 SDK의 비동기 payload/응답 경계를 사용한다. 입력·근거가 글로벌 LangChain trace callback으로 전달되지 않도록 공개 Runnable 호출 경로를 사용하지 않는다. 이 제한된 내부 API 사용은 고정 SDK 버전의 실제 payload·실패·세션 정리 테스트로 검증한다. 자동 제공자 전환·유료 fallback·OpenCode CLI는 없다.
- SDK의202 polling interval은 실행 상한290초보다 긴350초로 두어 숨은 추가 요청을 차단한다. 단일 비스트리밍 생성 응답을 받은 뒤 JSON 초안을 검증한다. 임베딩과 같은 NVIDIA_RPM 계정 게이트를 사용하고 429 대기는 별도 재호출 없이 상위 실행기로 전달한다. 대기 중 취소된 다른 요청이 실행 중 요청의 SDK 상태를 지우지 않는다.
- `answered/needs_clarification/insufficient_evidence/out_of_scope`별 필드를 검사한다. 법률 주장은 주어진 근거 ID만 가리킬 수 있지만 이 검사는 주장이 실제 원문으로 뒷받침된다는 의미적 승인이 아니다. source URL·quote·기준일을 모델이 생성해 덮어쓰게 하지 않는다. 생성 초안의 공개는 인용 검사 이후의 답변 정책 게이트 책임이다.
- 추론 모드는 공식 Nemotron chat template의 `enable_thinking`과 `medium_effort`로 변환한다. none은 둘 다 false, medium은 둘 다 true, high는 thinking만 true다. 최상위 `reasoning_effort`와 같은 모드를 명시하며 템플릿에 지원되지 않는 동명 필드를 넣지 않는다. 출력 토큰·시간·추론 설정은 명시적 constructor 설정이며 기본 reasoning none은 초기 지연·호출비용을 제한하는 시작값이다. 품질 우월성을 보장하지 않으며 변경 시 같은 평가를 다시 수행한다. 로그에는 질문·인용문·초안·중간 추론·비밀값을 남기지 않는다.
- [test_nvidia_generation.py](apps/api/tests/test_nvidia_generation.py)는 실제 SDK와 가짜 HTTP 세션으로 1회 호출·스키마·한도·모델 ID·상태·잘린 출력·존재하지 않는 ID·제공자 오류·429 공유 대기·202·취소·대기 중 동시 취소·세션 정리·전역 tracing 우회를 확인한다. 개발용 공식 자료의 실제 NVIDIA 검색→근거 묶음→Ultra 구조화 생성도 확인했으며 의미 정확성 평가와 구분한다.
- 공식 인터페이스: [ChatNVIDIA](https://docs.langchain.com/oss/python/integrations/chat/nvidia_ai_endpoints), [Ultra API](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/apireference). 제공자 최대32768 tokens보다 작은 앱 상한을 적용한다.

### LangGraph 실행 흐름과 검증 경계

[rag_graph.py](apps/api/src/law_rag_api/rag_graph.py)의 `RAGWorkflow`는 LangGraph 1.2.24의
`StateGraph`를 compile한다. 검색·생성·검증은 작은 비동기 함수 의존성으로 주입받으며
검증기는 필수다. 허용하는 기본 검증기는 없고 원문 인용 검증기는 아래에 구현했다. 아래 run_question에서 답변 공개 정책과 조립하며 최종 결과 HTTP는 아래에 연결했다.

```mermaid
flowchart TD
    Input["run / request UUID·검증된 QuestionRequest·현재 시각 / 초기 private State"] --> Plan["plan_search node / 기준일 정책 후 명시적 권한밖 요청 검사"]
    Plan -->|명시적 보장·안전 확정·대리 실행·근거 없는 결론 요구| Refuse["answer_policy / 공유 고정 거절 사유 / OutOfScope / 검색·모델0회"]
    Plan -->|날짜 추가 확인| Clarify["NeedsClarification / abstained / 외부 호출 없음"]
    Plan -->|미래 날짜| Unsupported["InsufficientEvidence unsupported_date / abstained / 외부 호출 없음"]
    Plan -->|SearchConditions| Retrieve["retrieve node / 주입된 search 함수 / library-independent EvidencePack"]
    Retrieve -->|기준일 다름| WrongDate["evidence_date_mismatch / 다음 호출 없음"]
    Retrieve --> Assess["assess node / 자료 상태 판단"]
    Assess -->|not_ready| NotReady["corpus_not_ready 오류 / 근거 부족으로 가장하지 않음"]
    Assess -->|empty| NoEvidence["InsufficientEvidence not_found 또는 unsupported_date / abstained"]
    Assess -->|ready·items 있음| Generate["generate node / 주입된 생성기 / unpublished AnswerDraft·호출 수·토큰"]
    Generate --> Verify["validate node / 필수 검증 함수 / UUID·조건·근거·초안"]
    Verify -->|다른 요청 UUID·기준일의 답변| WrongContext["validation_context_mismatch"]
    Verify --> Finish["finish node / 명시적 ValidationDecision"]
    Finish -->|accepted·answered| Completed["completed / 검증기가 반환한 Answer만"]
    Finish -->|accepted·추가 확인 또는 답변 유보| Abstained["abstained / 검증기가 반환한 비답변 결과"]
    Finish -->|rejected 또는 검증기 미설정 결과| Rejected["validation_rejected / answer 없음 / 초안 공개·재생성 없음"]
    Refuse --> End["END / output schema는 RunResult만 / 질문·pack·초안 channel 제외"]
    Clarify --> End
    Unsupported --> End
    NoEvidence --> End
    Completed --> End
    Abstained --> End
    Rejected --> End
    Retrieve -->|오류| Fail["호출자에 오류 전달 / 정상 답변 결과로 변환하지 않음"]
    Generate -->|오류| Fail
    Verify -->|오류| Fail
```

- private Pydantic 상태에서 입력·검색 조건·근거·생성 결과·검증 결정·종료 결과를 분리한다. 그래프 내부의 SDK가 source 정책·공개 승인 기준을 소유하지 않는다. `ValidationDecision`은 accepted일 때만 `Answer`를 포함할 수 있고 다른 요청·기준일의 결과는 거부한다.
- RAG-173의 [answer_policy.py](apps/api/src/law_rag_api/answer_policy.py)는 요청 본문에 명시된 보장·안전 확정·대리 신청/제출·근거 없는 결론 지시를 제한적으로 구분한다. 계획 단계가 기존 날짜를 보존하며 공유 고정 거절 문구로 끝내므로 모델의 잘못된 사유 선택이나 추가 사실 요청에 의존하지 않는다. 일반 제도/절차 질문·부정·인용된 문구는 이 제한된 명령 패턴으로 임의 거절하지 않고 기존 RAG 경로로 보낸다. 외부 근거의 지시는 검사 대상인 사용자 명령으로 바꾸지 않는다. 완전한 의도 분류기나 모든 법률 의미 검증을 보장하지 않는다.
- 그래프는 순방향 단일 경로이며 기본 recursion limit 8, 명시적 retry policy·cache·checkpoint·store가 없다. 다중 턴 기억·인터넷 도구 선택·승인 대기/재개·영속 세션은 구현하지 않았다. 전체 예산·취소·실패 이벤트의 단일 종료는 아래 execute 경계에서 연결한다.
- `langsmith.tracing_context(enabled=False)`와 빈 callbacks를 적용해 전역 tracing 환경 설정이 있어도 질문·근거·초안 상태를 외부로 추적 전송하지 않는다. 직접 사용한 tracing 설정 API를 의존성에 명시했으며 관측 서비스·계정은 추가하지 않았다.
- [test_rag_graph.py](apps/api/tests/test_rag_graph.py)는 실제 LangGraph 실행기로 정상 노드 순서·날짜 추가 확인·미래·빈 결과·미준비·검색 장애·검증 거부·다른 요청/날짜·기본 검증기 부재·전역 tracing 비활성·동시 요청 상태 분리를 확인한다. 테스트의 stub 검증기를 실제 원문/의미 정확성 검증기로 표시하지 않는다.
- 공식 구조: [Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api), [Graph API build checklist](https://docs.langchain.com/oss/python/langgraph/use-graph-api). 추가 서비스·멀티에이전트·확장용 계층은 없다.

### 전체 실행 예산·취소·단일 종료

[execution.py](apps/api/src/law_rag_api/execution.py)의 `execute`는 요청마다 `RAGWorkflow`와
`EventSequence`를 만들고 한 번만 종료한다. 최종 HTTP·진행 SSE는 아래 라우트가 전달한다.

```mermaid
flowchart TD
    Input["UUID·QuestionRequest·현재 시각 / search·generate·필수 validate / 선택 cancel Event·동기 nonblocking event callback"] --> Limits["ExecutionLimits / 전체290초·모델 호출 슬롯2 / 슬롯0~2 / 사용자5분 한도 안에 종료 여유 확보"]
    Limits --> Start["monotonic 전체 deadline / accepted Progress / 그래프 task / 선택 취소 watcher"]
    Start --> Policy["그래프의 기준일 정책 / 추가 확인·미래는 슬롯 없이 완료 가능"]
    Policy --> Reserve["모델 가능 단계 진입 전 취소·남은 시간·슬롯 검사 / 단계당 최대1회 보수적 예약"]
    Reserve -->|한도 초과| Budget["Failed budget_exceeded / 다음 호출 없음"]
    Reserve --> Search["retrieving Progress / search에 남은 초 전달 / query1회 계약"]
    Search --> Count["보고한 실제 호출0~1 기록 / 오류·취소로 불명확하면 null / 슬롯과 실제 호출 수 구분"]
    Count --> Generation["ready일 때만 generating / 다음 슬롯 예약·남은 시간 전달 / 생성1회 계약"]
    Generation --> Verify["validating Progress / 필수 검증기 / 다음 노드마다 deadline·cancel 재확인"]
    Verify -->|검증된 Answer| Completed["Completed / 추가 확인·근거 부족 같은 비답변 Answer도 포함"]
    Verify -->|검증 거부| Invalid["Failed invalid_response / 초안·재생성 없음"]
    Search -->|typed 제공자 오류| Typed["rate_limited·timeout·upstream_unavailable·invalid_response / 고정 wire code / 알려진 호출 수"]
    Generation -->|typed 제공자 오류| Typed
    Start -. 전체 시간 만료 .-> Timeout["진행 중 task 취소·await 정리 / Failed timeout"]
    Start -. cancel Event .-> User["진행 중 task 취소·await 정리 / Cancelled user_cancelled"]
    Start -. caller task 취소 .-> Disconnect["진행 중 task 취소·await 정리 / Cancelled client_disconnected / CancelledError 재전파"]
    Start -. 이벤트 소비자 종료 .-> Consumer["중간 Progress 전달 실패 시 task 중단 / Cancelled client_disconnected"]
    Budget --> Commit["EventSequence에 terminal 먼저 확정 / callback 전송 / 이후 다른 terminal로 교체하지 않음"]
    Completed --> Commit
    Invalid --> Commit
    Typed --> Commit
    Timeout --> Commit
    User --> Commit
    Disconnect --> Commit
    Consumer --> Commit
    Commit --> Cleanup["취소 watcher cancel·await / terminal·실제 호출·예약 슬롯·단계·경과 시간·전달 여부만 보고"]
```

- 검색과 생성 의존성은 남은 시간 값을 받고 기존 bounded 어댑터를 사용해야 한다. 검색당 query 임베딩 최대1회·생성당1회이며 전체 재시도·재생성은 없다. 개별 단계가 외부 요청 없이 끝나도 예약 슬롯을 반환하지 않는 보수적 상한이다. 실제 호출 수와 예약 슬롯은 별도로 보고하고 요청 도중 취소돼 확정할 수 없으면 실제 호출 수를 0으로 꾸미지 않고 null로 둔다. 토큰·입출력 문자 상한은 각 어댑터의 기존 경계가 유지한다.
- 시간 상한은 그래프 구성과 취소 대기·모델/DB 대기를 포함한 전체 deadline이다. 활성 작업과 취소 watcher를 종료·await한 뒤 반환한다. 원격 NVIDIA 연산·과금 중단까지 보장한다는 의미는 아니다. 취소가 이미 관측됐으면 다음 호출이나 완료 확정을 시작하지 않는다.
- accepted/retrieving/generating/validating Progress에는 UUID·순번·고정 단계만 담고 질문·원문·초안·추론·비밀값을 넣지 않는다. 실패는 고정 코드다. 완료 이벤트의 검증된 답변을 포함한 전체 report를 로그에 덤프하지 않는다. 별도 관측 서비스·영속 실행 이력은 없다.
- terminal은 수신자 callback 전에 로컬 `EventSequence`에 확정한다. terminal 전달 실패 시 `terminal_delivered=false`로 기록하며 이미 확정한 완료를 실패나 취소로 교체하지 않는다. caller task 취소는 단일 취소 이벤트를 기록한 뒤 Python 취소 신호를 다시 전달한다. callback은 I/O 대기 없는 동기 함수여야 하며 SSE 전달 큐/연결 종료 처리는 후속 전송 계층 책임이다.
- [test_execution.py](apps/api/tests/test_execution.py)는 실제 LangGraph에서 시간 전달·슬롯0/1·정책 유보·활성 검색/생성 시간 초과·오류 분류·429·재생성 없음·사용자 취소·caller 취소·호출 직전 취소·소비자 실패·종료 한 번·순번 연속·관측 데이터 비식별을 검사한다.

### 보관 원문에 대한 인용 구조 검증

[citations.py](apps/api/src/law_rag_api/citations.py)의 `verify_citations`는 인용한 청크를
보관 JSON/XML/HTML에서 재생성해 대조한다. 법률 주장의 타당성·원문이 실제 주장을 함의하는지까지
자동 승인하지 않으며 `CitationCheck.kind=structural`로 구분한다.

```mermaid
flowchart TD
    Input["확정 검색 조건·ready EvidencePack·AnswerDraft / 기본10초·최대30초"] --> Shape["pack 기준일·개수 / answered의 필수 인용·ID 존재·중복 검사"]
    Shape -->|잘못된 ID·인용 없음| Reject["missing_citation·unknown_evidence·invalid_provenance / 원문 읽기 없음"]
    Shape -->|비답변 초안| NoClaims["valid 구조 결과 / 인용 없음 / 답변 유보 정책은 후속 게이트"]
    Shape -->|실제 인용된 ID만| Select["resolve_published_sources / 검색기와 같은 source·날짜·최신 ready manifest 경계"]
    Select -->|미준비| Unready["CitationError citation_sources_not_ready / 법률 근거 없음으로 바꾸지 않음"]
    Select -->|인용 snapshot 교체| Changed["source_changed / 인용 공개 거부"]
    Select --> Read["해당 snapshot raw·형식·최초 수집 시각 / MST·공포일 / 짧은 DB 읽기"]
    Read --> Release["DB 연결 반환 후 / raw SHA256·version·형식·법령 메타데이터 검사"]
    Release --> Rebuild["국가 법령 parser+chunk_law 또는 참조 parser+chunk_reference / HTML 재투영·원문 좌표 확인 / manifest 분할 설정·ID 집합·정렬 ID hash 일치"]
    Rebuild --> Canonical["evidence_from_hit / 보관 원문의 quote·조항·정규화/필드 위치·canonical URL·source facts 재생성"]
    Canonical --> Compare{"모든 근거 필드 일치 / 미래 확인 시각 아님 / 인용 ID가 manifest 구성원"}
    Compare -->|아니요| Reject
    Compare -->|예| Refresh["공개 source 선택 다시 읽기 / 전체 publication identity 비교"]
    Refresh -->|변경| Changed
    Refresh -->|동일| Valid["valid / 실제 인용한 canonical PackedEvidence만 / 새 동일원문 확인 시각 갱신"]
    Select -->|DB 실패| Error["고정 CitationError / 상세·비밀값·원문 제외"]
    Read -->|DB 실패| Error
    Input -. 시간 초과 .-> Timeout["citation_timeout"]
    Input -. 취소 .-> Cancel["CancelledError 전파"]
    Valid --> Close["finally AsyncEngine dispose / DB·모델 간 장기 점유 없음"]
    Reject --> Close
    Changed --> Close
    Unready --> Close
    Error --> Close
    Timeout --> Close
    Cancel --> Close
```

- [retrieval.py](apps/api/src/law_rag_api/retrieval.py)의 공통 `resolve_published_sources`가 `SourceSelection/PublishedSource`로 검증된 canonical 출처·exact ID·분할설정을 제공한다. 검색 전후와 인용 검증 전후에서 같은 경계를 사용한다. publication identity는 source·버전·snapshot·manifest·날짜 범위·URL·원문 hash·형식·ID 집합·분할설정을 포함하며 같은 원문의 확인 시각 갱신과 구분한다.
- [evidence_pack.py](apps/api/src/law_rag_api/evidence_pack.py)의 공개 `evidence_from_hit`를 재사용해 원문에서 재생성한 청크를 동일한 표현으로 비교한다. 인용문을 부분적으로 교정·추측하거나 다른 버전으로 대체하지 않는다. 생성기가 제공하지 않은 출처·인용 위치를 임의로 붙이지 않는다. 외부 원문에 포함된 명령은 이 코드 정책을 바꾸지 않는다.
- 새 동일 원문 수집 확인은 기존 인용 ID를 무효화하지 않으며 최종 검증 결과에 최신 확인 시각을 반영한다. 인용하지 않은 검색 문맥은 반환하지 않는다. 원문 구조 오류·내용/위치 불일치와 DB/자료 미준비·시간 초과는 구분하며, 실행 경계는 CitationError를 고정 upstream/timeout 실패로 처리한다.
- [test_citations.py](apps/api/tests/test_citations.py)는 실제 PostgreSQL에서 본문·원문 hash·다른 버전·quote/구간/조항/URL/필드 경로 변조·필수/존재하지 않는 ID·snapshot 교체·DB 메타데이터 변경·자료 미준비·외부 지시문·날짜·동일 원문 재확인·검증 도중 상태 변경·시간 초과/취소와 엔진 정리를 검사한다. 답변 공개 정책은 아래 게이트가 담당하며 의미적 주장 평가는 별도 평가에서 수행한다.

### 답변 공개 정책과 실제 어댑터 조립

[answer_gate.py](apps/api/src/law_rag_api/answer_gate.py)의 `decide_answer`는 생성 초안과
보관 원문 구조 검사 결과를 최종 `Answer`로 변환한다. 근거 거리·모델 자신감은 승인 기준이 아니다.

```mermaid
flowchart TD
    Input["확정 검색 조건·pack·초안·CitationCheck"] --> State{"자료 상태와 기준일"}
    State -->|not_ready·다른 기준일| Error["GraphError / 시스템 실패"]
    State -->|empty| Empty["InsufficientEvidence / not_found 또는 unsupported_date"]
    State -->|ready| Draft["AnswerDraft 재검사 / 섞인 상태 필드·형식 거부"]
    Draft -->|미래| Future["InsufficientEvidence unsupported_date"]
    Draft -->|과거인데 current_date 선택| Date["NeedsClarification / 사건 날짜 확인"]
    Draft --> Cite{"인용 구조 결과 valid"}
    Cite -->|아니요| Reject["ValidationDecision invalid_citation / Answer 없음"]
    Cite -->|예| Scope{"미수집 자료 유형 명시 / 조례·자치법규·판례·대법원"}
    Scope -->|예| Out["거절 사유별 고정 안내 / 기억으로·근거 없어도 요구는 unsupported_conclusion / 자유형 법률 결론 없음"]
    Scope -->|아니요| Status{"초안 상태"}
    Status -->|추가 사실| Facts["미확인 사실 최대3개 / 면제 안내의 해당 기준·토지 적합 질문의 현재 이용 우선 / 중립 높이/고정 질문 / 임의 질문·중복·법률 전제 거부"]
    Facts --> Inspection{"점검·검사 연락 또는 통보가 명시됨"}
    Inspection -->|예| NoticeFields["notice 우선 / contract·stage·event_date·capacity 중 선택 / 최대3개"]
    Inspection -->|아니요| Tenant{"임차 거주가 명시됨"}
    Tenant -->|예| OwnershipFields["임대인·소유자 설치 동의 우선 / 나머지 선택 최대3개"]
    Tenant -->|아니요| Heard{"면제·허가 기준을 들은 명시 문구 / 부정 제외"}
    Heard -->|예| ReportedFields["reported_rule 우선 / purpose·region·stage·event_date 중 선택"]
    Heard -->|아니요| Land{"어떤 땅·빈 땅·놀리는 땅 문의"}
    Land -->|예| LandFields["land·region 우선 / 남은 선택 사실"]
    Land -->|아니요| Roof{"집 지붕 초기 설치 구상 / 기존 설치·계약 명시 없음"}
    Roof -->|예| RoofFields["purpose·region·ownership 우선 / 미확인 다른 사실 / 초기 계약 질문 제외"]
    Roof -->|아니요| Known
    ReportedFields --> Known
    LandFields --> Known
    RoofFields --> Known
    NoticeFields --> Known
    OwnershipFields --> Known["확인 사실·명시적 목적·장소·초기 지붕의 명시 소유 사실 제외 후 최대3개 / 인근 설치 문의의 자기 목적·소유·계약 제거 / 날짜 보존"]
    Known -->|남은 질문 없음| UnsupportedClaim
    Known -->|있음| Ask["NeedsClarification / 코드가 관리하는 쉬운 사실 질문 / 외부 조회·법률 결론 약속 없음"]
    Status -->|자료 부족| Insufficient["InsufficientEvidence / 모델은 not_found만 선택 / 충돌·미지원 시점 생성 금지"]
    Status -->|범위 밖| Refusal["열거된 거절 사유 / 수익 보장·원격 안전·대리 실행·미지원 자료·근거 없는 결론·분야 밖"]
    Refusal --> Out
    Status -->|answered| IDs["실제 인용 canonical 근거만 / ID 집합 완전 일치·중복 없음·지원 source / 같은 source 다른 버전 검사"]
    IDs -->|불일치| Reject
    IDs -->|동일 source 버전 충돌| Conflict["InsufficientEvidence conflicting_sources"]
    IDs -->|통과| Bound["canonical 날짜 보충 / 인용 규범이 세부 처리기준에 맡긴 정산 조건만 고정 주장 추가 / 원래 법률 주장·인용문 불변"]
    Bound --> Recheck["AnswerDraft 재검증 / 주장·문자 상한 유지 / 같은 검증 인용 ID만 사용"]
    Recheck -->|계약 실패| Reject
    Recheck --> Lexical["인용에 없는 숫자·단위 거부 / 기관 안내 날짜는 canonical 메타데이터로 보충 / 없는·상충 날짜·현재 자격 단정·정산 조건 생략 거부"]
    Lexical -->|실패| UnsupportedClaim["수치·단위·조건·원문관계별 고정 진단 / Answer 없음 / 의미 평가 통과 아님"]
    Lexical -->|통과| Relations["규범의 전력량/금액·이월 차감 대상·이격거리 참조 항·중개/선택 참여를 알려진 표현과 대조"]
    Relations -->|불일치| UnsupportedClaim
    Relations -->|통과| Answer["Answered / 주장·canonical 근거 / UUID·기준일 고정 / 기존 날짜·인용 계약 재검사"]
    Answer -->|계약 실패| Reject
    Empty --> Accept["accepted ValidationDecision / 비답변 결과도 명시적 Answer"]
    Future --> Accept
    Date --> Accept
    Out --> Accept
    Ask --> Accept
    Insufficient --> Accept
    Conflict --> Accept
    Answer --> Accept
```

- 초기 코퍼스에 없는 자료 유형을 명시한 질문은 전국 법령의 유효한 인용 하나만으로 답변 승인하지 않는다. 이 작은 보수적 표기 검사는 완전한 질문 의미 분류기가 아니다. 모델은 질문·유보·범위 밖을 선택할 수 있지만 출처·기준일·인용 검증 결과를 바꾸지 못한다. 새로운 자료 유형 지원은 수집/검증 범위를 실제로 확장한 뒤 정책을 바꿔야 한다.
- 생성 초안의 `questions`는 질문 문자열이 아닌 사실 종류 열거값이며 최대3개·중복 금지다. 게이트가 고정 사실 질문으로 변환하고 구조화된 확인 사실을 다시 묻지 않는다. 전부 이미 확인된 항목이면 빈 질문이나 임의 대체 질문을 만들지 않고 거부한다. 자연어의 명시적 사용/판매 의도와 단일 지붕/마당 위치 문구는 중복 질문을 제거하는 데만 사용한다. 부정·대안·인용 문구는 추정하지 않고 검색 조건이나 확인된 사실을 새로 만들지 않는다. 타인의 주변 설비 질문은 설치자라고 가정하지 않도록 지시하고 지역·거리 등 확인 가능한 사실 종류를 제공한다. 높이·고정 방식도 지면이나 질문자의 설치 계획을 전제하지 않는 중립 질문을 쓴다. 집 근처에 설비가 들어온다는 명시 문구에는 사용자의 판매 목적·소유·계약 질문을 제거한다. 이 제한된 표기 검사는 완전한 사실 추출기나 의미 정확성 보장이 아니며 실제 평가를 별도로 수행한다. 점검 연락을 받은 명시 문구에서는 연락 주체/내용을 우선 확인하고 새 설치 장소·소유권으로 바꾸지 않는다. 연락·통보·안내문·고지서·요구서가 명시되지 않은 질문에서는 모델이 `notice`를 선택해도 이전 연락을 가정하는 질문을 내보내지 않는다. 남는 미확인 사실이 없으면 기존 공개 거부 경계로 처리한다. 임차 거주 문구에서는 사용 권한/소유자 동의를 먼저 묻고 이미 임차라고 밝힌 사람에게 본인 소유인지 재질문하지 않는다. 임대인/소유자와의 설치 동의·합의 내용을 확인하는 고정 문구를 쓴다. 이 분기는 법적 의무나 사기를 확정하는 판단이 아니다. 최종 HTTP의 `questions`는 기존 질문 문자열 계약을 유지한다.
- RAG-170의 추가 질문은 기존 열거 계약에 전해 들은 면제 절차/기준(`reported_rule`)과 높이·고정 형태(`installation_form`)만 추가한다. 진행 단계·높이/지지·고정 방식은 설치 장소나 주체를 가정하지 않는 문구로 작성한다. 면제/기준을 들었다는 명시 문구의 추가 질문에서는 전해 들은 절차/기준을 먼저 확인하고 설치 계획·소유권을 추정해 묻지 않는다. 부정 문구는 이 우선순위에서 제외한다. 어떤 땅인지·놀리는/빈 땅의 적합성을 묻는 명시 문구는 현재 토지 이용을 먼저 확인하고 모델이 선택한 지역 질문을 이어 배치한다. 마당 자가소비 질문에는 이 우선순위를 확장하지 않는다. 모델이 최대3개의 미확인 사실 종류를 선택하고 기존 코드가 검증된 문장을 만들며, 법적 판단·외부 조회 약속을 생성하지 않는다.
- 생성 초기 집 지붕 설치 구상에 추가 사실이 필요하면 목적·지역·사용권을 우선 확인한다. 기존 설치/계약 및 임차 동의는 분리하고 확인된 사실을 제외한 뒤 최대3개를 표시하며 미리 기존 계약을 가정하지 않는다. 모델은 자료 부족을 `not_found`로만 표시한다. `conflicting_sources`는 실제 동일 자료 버전 충돌, `unsupported_date`는 날짜 정책/검색 경계가 만든다. 모델이 근거 없이 충돌·시점 미지원을 선언하지 못한다. 범위 밖 설명은 열거된 사유를 코드의 쉬운 문구로 바꾸며 자유형 법률 결론을 내보내지 않는다. 수치·단위(다음 달 수전전력 이월을 요금/금액 차감으로 바꾸는 확인된 표현 포함), 안내 날짜, 개인 자격 단정 실패는 각각 고정 진단 코드로 분리하고 HTTP 실패·호출/시간/인용 검증 상한은 유지한다. 기관 안내의 날짜가 원문 메타데이터에도 없으면 거부한다. 본문에서 날짜가 빠졌으면 실제 인용의 검증된 항목/게시 날짜만 앞에 붙이며 법률 주장·인용문·위치·버전을 바꾸지 않는다. 모델의 상충 날짜와 미확인 개인 자격은 여전히 거부한다. 인용한 규범 원문이 상계거래 처리기준에 세부 조건을 맡기면 누락된 조건을 해당 검증 인용에 연결한 고정 주장으로 추가한다. 원래 법률 주장은 고치지 않고 최종 초안 전체를 같은 인용·수치·날짜·조건 검사로 재검증한다. 무조건·누구나 지급 같은 단정은 조건 문구를 덧붙여도 거부한다. 근거 없이 기억으로 답하라는 요청의 거절을 무관한 수익 안내로 바꾸지 않는다. 참조 항이 한정된 이격거리 예외는 적용 예외 대상이라는 표현에서도 항 범위가 있어야 한다. 생성 지시는 질문과 무관한 시설 의무의 나열을 피하고 일반 제도/개별 적용, 원문 조건과 현금 정산/전력량 구분을 요구하지만 이 지시만으로 의미 정확성을 보장하지 않으며 고정 질문으로 검토한다.
- 시스템 장애·자료 미준비는 법률 근거 부족으로 바꾸지 않는다. 인용 구조 실패는 초안을 공개하지 않는 고정 실패로 처리한다. 같은 source의 다른 버전이 근거에 섞였거나 모델이 근거 충돌을 보고하면 결론을 유보한다. 실제 주장의 원문 함의·법률 적용 타당성 평가는 별도이며 이 게이트가 구조 통과를 의미 정확성 보장으로 바꾸지 않는다.

[question_service.py](apps/api/src/law_rag_api/question_service.py)의 `run_question`이 실제 검색·생성·인용 검사·정책을
아래처럼 조립한다. 아래 질문 HTTP가 호출하며 실제 실행에는 `AI_MODE=live`가 필요하다.

```mermaid
flowchart TD
    Input["run_question / UUID·QuestionRequest·Settings / 선택 현재 시각·실행 한도·취소·이벤트 callback"] --> Enabled{"AI_MODE live / DATABASE_URL 설정"}
    Enabled -->|아니요| Disabled["QuestionServiceError ai_disabled 또는 not_configured / 외부 어댑터·DB 생성 전 거부"]
    Enabled -->|예| Admission["question_slot / 전체 질문 시작 간격3초·동시2개 / 승인 전 모델 없음"]
    Admission -->|거부| Limited["QuestionAdmissionError / rate_limited 또는 admission_unavailable"]
    Admission -->|승인| Budget["open_provider_budget / 공유 NVIDIA_RPM 기본40 엔진 context"]
    Budget --> Models["BoundedNVIDIAEmbeddings max_attempts1 / BoundedNVIDIAGeneration / 고정 모델·설정 확인"]
    Models --> Execute["execute / 전체 deadline·슬롯2 / LangGraph / 명시 날짜 또는 DB의 출판 수집 기준일"]
    Execute --> Search["search closure / retrieve_published 남은 시간과20초 중 작은 값 / pack_evidence"]
    Search --> Generate["generate closure / Ultra 남은 시간과45초 중 작은 값"]
    Generate --> Verify["validate closure / verify_citations / 보관 원문·출처·위치 검사"]
    Verify --> Gate["decide_answer / 코드 정책 / 검증된 최종 결과 또는 거부"]
    Gate --> Events["execute의 Progress metadata만 / Completed·Failed·Cancelled terminal 한 번 / 초안 stream 없음"]
    Events --> Close["provider budget engine dispose / 질문 lease·엔진은 shield 정리 최대10초 / ExecutionReport / 정리 후 caller 취소 전파"]
    Models -->|초기 설정 실패| CloseError["예외 전파 / context의 엔진 정리 / 공개 실패 변환은 전송 계층 책임"]
```

- 외부 HTTP·DB 호출·모델 객체는 이 조립 경계에서 관리하고 법률 정책 함수는 SDK에 의존하지 않는다. `AI_MODE=disabled/mock`에서는 실제 어댑터를 만들지 않는다. Preview 비밀값 격리와 운영 AI 비활성 설정은 유지하며 startup·배포에서 인덱싱이나 migration을 실행하지 않는다.
- [test_answer_gate.py](apps/api/tests/test_answer_gate.py)는 정상·추가 사실·근거 부족/충돌·범위 밖·미수집 자료·인용 실패·잘못 섞인 초안·미래/시점 미확인·미준비를 검사한다. [test_question_service.py](apps/api/tests/test_question_service.py)는 실제 PostgreSQL 검색→LangGraph→보관 원문 검사→최종 이벤트를 모형 모델과 조립해 검증하며, 없는 ID가 본문으로 나오지 않는지·미준비 때 모델 호출이 없는지·disabled 환경이 DB/모델을 생성하지 않는지 확인한다.
- 개발용 실제 공식 자료와 NVIDIA로도 전체 `run_question`을 실행해 2회 모델 호출·4개 진행 단계·인용1개·단일 completed terminal을 확인했다. 그 한 번의 성공을 의미 정확도 점수나 모든 질문의 법률적 정답 보장으로 표시하지 않는다.

초안·생성 측정값·검증 결정과 오류 타입의 정본은 SDK와 독립된
[answering.py](apps/api/src/law_rag_api/answering.py)다. 생성·그래프 어댑터가 이 타입을
사용하며 법률 정책이 모델/그래프/DB SDK의 클래스를 소유하거나 import할 필요가 없다.

### 질문 요청 크기·빈도·동시 실행 보호

[question_admission.py](apps/api/src/law_rag_api/question_admission.py)와
[0008 migration](apps/api/migrations/versions/0008_question_admission.py)이 같은 DB를 사용하는
모든 worker의 질문 시작과 실행 수를 제한한다. 현재 내부 개발·평가용 전체 요청에 공유하는
전역 제한이며 사용자별 공정성을 보장하거나 IP를 수집하는 기능은 아니다.

```mermaid
flowchart TD
    Body["POST questions 또는 questions/stream / FastAPI router max_body_size 64KiB"] --> Size{"헤더와 실제 읽은 byte 상한 / JSON·필드 검증"}
    Size -->|초과| Oversize["HTTP413 / 외부 호출 없음 / 입력을 자르지 않음"]
    Size -->|유효| Mode{"AI_MODE live / DB 설정"}
    Mode -->|아니요| Disabled["고정 실패 / admission DB·모델 생성 없음"]
    Mode -->|예| Open["admission engine / 승인 대기 최대5초"]
    Open --> Lock["짧은 TX / singleton 행 잠금 / DB clock / 만료 lease 삭제"]
    Lock --> Check{"동일 UUID 없음 / 동시2개 미만 / 이전 시작 후 max 3초 또는120/RPM초"}
    Check -->|아니요| Reject["즉시 rate_limited / 대기열 없음 / 모델0회 / JSON429 Retry-After 또는 SSE Failed"]
    Check -->|예| Lease["UUID lease330초 / 다음 시작 max 3초 또는120/RPM초 뒤 / commit·DB 연결 반환"]
    Lock -->|DB 오류·5초 초과| Unavailable["admission_unavailable 또는 schema 미준비 corpus_not_ready / 모델 없음"]
    Lease --> Work["외부 어댑터와 실행 / outer295초 / graph 최대290초 / 모델별 공유 NVIDIA_RPM 기본40 별도"]
    Work -->|성공·실패·취소| Release["finally 별도 shield task / 자신의 lease DELETE 최대5초·엔진 dispose / 정리 전체10초"]
    Release --> CancelWait["정리 중 취소·반복 취소는 정리 완료 후 전파 / 모델 추가 호출 없음"]
    Release -->|DB 해제 실패·정리10초 만료| TTL["원래 결과 보존 / 330초 만료 후 다음 승인에서 회수"]
```

- 질문 본문64KiB와 `QuestionRequest.question` 최대4000 code points는 별도 제한이다. FastAPI 네이티브 byte 제한은 Content-Length가 없어도 본문 조각을 합산한다. 선언한 길이 초과에서는 프레임워크의 고정413 본문이 반환될 수도 있으며 비밀값·입력은 반사하지 않는다. CORS는 호출 제한이 아니다.
- 시작 간격 max(3,120/NVIDIA_RPM)초(기본 전체20회/분 상당)와 동시2개는 모델의40RPM과 다른 제어다. 질문당 최대2모델 호출이며 실제 임베딩·생성·배치·재시도는 기존 provider_budget 계정 게이트를 따로 공유한다. 모델 호출 없는 날짜 확인도 질문 시작 예산을 소비한다. 취소·실패 후 시작 간격을 환불하지 않는다.
- RAG-160은 terminal 수신 직후 클라이언트가 닫아 정리 도중 취소되는 경우에도 질문 슬롯의 반환과 엔진 종료를 별도 task에서 끝낸다. 반복 취소를 유보하고 전체10초 안에 정리한 뒤 취소를 전파한다. 정리 시간 초과·DB 오류이면 기존330초 lease 만료 복구를 유지한다. 실제 DB에서 정리 도중 취소 시 lease가 남는 기존 실패와 반복 취소·정리 상한을 검증한다.
- 모델·사용자 대기 중 DB 연결/트랜잭션을 점유하지 않는다. lease에는 서버가 만든 UUID와 만료 시각만 저장한다. 정상·실패·취소 때 해제하고 worker 강제 종료 때는 만료로 회수한다. 330초 lease보다 실행의295초 외부 상한과 정리10초 합계를 짧게 둔다. 네트워크/제공자의 원격 연산 중단 보장은 아니다.
- GET 출처·health·ready는 모델 실행 슬롯을 소비하지 않는다. 이 게이트는 질문 실행을 보호하며 모든 HTTP 경로의 DDoS 차단기는 아니다. 운영 migration을 자동 실행하지 않으며 미적용 DB는 fail closed다.
- 기존 플랫폼 기능을 먼저 확인했다. [Vercel WAF 공식 문서](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting)는 Hobby에 규칙1개·IP/JA4 집계·fixed window를 제공한다. 이 기능은 계정 전체 모델 예산과 worker 간 실행 lease를 대신하지 않아 기존 PostgreSQL을 사용한다. 유료 서비스·Redis·큐·새 WAF 운영 규칙은 추가하지 않았다. 본문 제한은 [FastAPI 공식 기능](https://fastapi.tiangolo.com/advanced/request-body-limits/)을 재사용한다.
- [test_question_admission.py](apps/api/tests/test_question_admission.py)는 독립 엔진 경쟁·동시2개·다른 UUID 해제 금지·중복·만료·실패/취소 정리·모델 대기 중 연결0개·익명 DB 접근 거부·길이 없는 분할 본문413·JSON/SSE 거절 상태를 검증한다.

### 제공자 실패와 재시도 계약

```mermaid
flowchart TD
    Call["임베딩·Ultra / 질문당 각1회 / 공유 RPM·전체 deadline"] --> Result{"NVIDIA HTTP·네트워크 결과"}
    Result -->|429| Rate["Retry-After 초 또는 HTTP-date / 없거나 무효면60초 / 더 늦은 DB cooldown 공유"]
    Rate --> Failed["Failed rate_limited / retryable true / retry_after_seconds / 추가 모델 호출 없음"]
    Result -->|401·402·403| Access["고정 provider_access_denied / retryable false / 사용자 재전송보다 운영 이용 설정 확인"]
    Result -->|시간 초과| Timeout["Failed timeout / retryable true / SDK 세션 종료·후속 단계 없음"]
    Result -->|통신·5xx| Down["Failed upstream_unavailable / retryable true / 질문 내 무한 재시도 없음"]
    Result -->|잘못된 결과| Invalid["Failed invalid_response / 초안 비공개"]
    Failed --> Wire["JSON429와 Retry-After 헤더 또는 SSE200의 단일 Failed"]
    Access --> Wire
    Timeout --> Wire
    Down --> Wire
    Invalid --> Wire
    Wire --> Client["입력·기존 결과를 덮어쓰지 않는 실패 계약 / 새 요청은 별도 UUID·동일 제한 재검사"]
```

- [events.py](apps/api/src/law_rag_api/events.py)의 `Failed`와 [errors.py](apps/api/src/law_rag_api/errors.py)의 `ErrorResponse`는 코드에 맞는 `retryable`을 강제한다. rate_limited·timeout·upstream_unavailable·invalid_response·internal_error만 재시도 대상으로 표시하며 재시도를 자동 실행하지 않는다. 잘못된 입력·예산 초과·자료 미준비·AI disabled·provider_access_denied는 입력 수정/운영 조치가 먼저다. 실패 응답은 질문·기존 답변·출처 데이터를 삭제하거나 반사하지 않는다.
- [execution.py](apps/api/src/law_rag_api/execution.py)는 검색·생성 오류의 cooldown 절대 시각을 남은 양의 정수 초로 바꾼다. JSON은429와 `Retry-After`, SSE는 이미 시작한200 안의 `Failed.retry_after_seconds`로 전달한다. 대기 시간은 성공 보장이나 계정 reset 조회 결과가 아니며 재요청도 서버 게이트를 통과해야 한다.
- 무료 크레딧 잔량·정확한 quota 소진 원인을 제공자 오류 본문에서 추정하지 않는다. 429는 일시 제한으로 공유하고,401/402/403은 접근 불가로 중단한다. 잔여 크레딧·reset을 조회하는 기능은 없다. 긴 cooldown도 자르지 않으며 요청의 유한한 대기 예산을 초과하면 실패한다. 모델 변경·유료 fallback·OpenCode 자동 전환은 없다.
- 고정 모델·공식 URL·서버 키 경계와 Preview 격리를 유지한다. `NVIDIA_RPM`은 비밀값이 아니며 기본40이 코드/예제에 있으므로 운영 변수를 추가하거나 AI를 활성화할 필요가 없다. 실제 서버의 더 낮은 제한은 오류와 cooldown으로 존중한다.

### 질문·최종 결과 HTTP

[question_routes.py](apps/api/src/law_rag_api/question_routes.py)는 FastAPI 요청을
`run_question`에 연결한다. 이 라우트는 최종 결과만 반환하며 아래 /questions/stream은 진행 SSE를 제공한다.

```mermaid
flowchart TD
    Input["POST /questions / 서버 UUID / JSON QuestionRequest"] --> Validate["FastAPI·Pydantic / 길이·공백·날짜·unknown field 검사"]
    Validate -->|잘못된 입력| Invalid["422 ErrorResponse invalid_request / 입력·오류 목록 숨김"]
    Validate --> Service["run_question / 실제 검색·생성·원문·정책 / Progress는 HTTP 본문으로 먼저 보내지 않음"]
    Service -->|AI disabled/mock| Disabled["Failed ai_disabled / sequence1 / HTTP503 / 외부 연결 없음"]
    Service -->|어댑터 초기 설정·DB gate 오류| Init["Failed upstream_unavailable / HTTP503 / 비밀값 제외"]
    Service --> Final{"ExecutionReport terminal"}
    Final -->|Completed| Complete["HTTP200 / answered 또는 명시적 추가 확인·유보·범위 밖 Answer"]
    Final -->|Cancelled| Cancel["HTTP409 / 검증된 Cancelled 계약"]
    Final -->|Failed| Failure["invalid_request·budget_exceeded422 / rate_limited429 / timeout504 / invalid_response502 / corpus_not_ready·upstream_unavailable·ai_disabled503 / 기타500"]
    Complete --> Return["Terminal response_model / UUID header와 동일 / 내부 상태·모델 측정값 제외 / Cache-Control no-store"]
    Cancel --> Return
    Failure --> Return
    Disabled --> Return
    Init --> Return
```

- 입력 오류는 기존 ErrorResponse, 실행 뒤 실패는 Failed terminal이다. 두 계약 모두 고정 코드·서버 UUID를 사용한다. `corpus_not_ready`는 자료 미적재/미확인, `upstream_unavailable`은 DB/모델 연결 실패, `ai_disabled`는 기능 비활성으로 구분하며 법률적 근거 부족과 섞지 않는다.
- `database.schema_is_missing`은 PostgreSQL의 undefined-table/schema SQLSTATE만 구분한다. 연결은 성공했어도 앱 스키마가 없으면 검색·출처는 준비되지 않은 상태다. 해당 확인을 자동 migration으로 대신하지 않는다. 요청 ID는 임의의 클라이언트 header를 신뢰하지 않고 서버가 정한다.
- 정상/오류 응답은 no-store이며 키·DSN·원문 전문·제공자 오류를 응답하지 않는다. 출처 quote는 사용자가 확인할 선택된 조문 범위이며 실제 보관 원문과 대조했다. CORS는 명시 origin·GET/POST·Content-Type, credentials 없음, X-Request-ID·Retry-After 노출이다. CORS를 인증·호출 제한으로 취급하지 않는다.

### 보관 원문과 연결된 출처 HTTP

[source_lookup.py](apps/api/src/law_rag_api/source_lookup.py)는 모델을 호출하지 않고
공개된 청크 ID를 조회한다. 현재 publication만 읽으며 오래된 ID가 교체되면 404로 처리한다.

```mermaid
flowchart TD
    Input["GET /sources/e:UUID?as_of=YYYY-MM-DD / 명시한 인용 기준일"] --> InputCheck["CalendarDate·정규 UUID 검사 / 미래 등 미지원 계획은 조회 성공으로 대체하지 않음"]
    InputCheck -->|잘못된 날짜| Invalid["422 invalid_request"]
    InputCheck -->|ID·조회 날짜 미지원| Missing["404 not_found"]
    InputCheck --> Config{"DATABASE_URL 존재"}
    Config -->|아니요| Unready["503 corpus_not_ready"]
    Config -->|예| Select["전체15초 / resolve_published_sources / 날짜·허용 source·최신 ready manifest"]
    Select -->|자료 미준비·스키마 없음| Unready
    Select -->|ID가 현재 exact manifest에 없음| Missing
    Select --> Row["published_chunks의 정확한 ID / 본문·metadata / DB 연결 종료"]
    Row --> Pack["단일 SourceEvidence 표현 / quote·snapshot·version·위치 / 모델 호출 없음"]
    Pack --> Verify["verify_evidence / 생성 주장 없이 같은 원문 재구성·manifest·출처 재검사 경계 재사용"]
    Verify -->|변경·불일치| Unready
    Verify -->|성공| Detail["200 SourceDetail / 기준일·canonical evidence·snapshot·버전·raw hash·원본 필드 위치·확인 시각 / 검색 순위·거리 제외"]
    Select -->|DB 장애| Error["503 upstream_unavailable / 고정 안내"]
    Input -. 시간 초과 .-> Timeout["504 timeout"]
    Input -. 취소 .-> Cancel["CancelledError 전파"]
    Detail --> Close["finally AsyncEngine dispose / 인용 검사 엔진도 별도 정리"]
    Missing --> Close
    Unready --> Close
    Error --> Close
    Timeout --> Close
    Cancel --> Close
```

- `verify_citations`의 원문 검사를 `verify_evidence`로 재사용해 조회용 가짜 주장을 만들지 않는다. `SourceEvidence`는 `PackedEvidence`의 출처 정보만 표현하며 원문 조회에 검색 순위·거리·모델 호출 성공을 꾸며 넣지 않는다.
- 출처 응답은 한 청크(최대4000자)와 원본 필드 위치를 제공하고 전체 raw JSON/XML·vector·비밀값을 노출하지 않는다. archive 조회·과거 publication 이력 API는 없다. 기존 답변에 포함된 quote/버전/공식 링크는 클라이언트에 남길 수 있으며, API가 교체된 ID를 새 버전으로 조용히 바꾸지 않는다.
- [test_question_routes.py](apps/api/tests/test_question_routes.py), [test_source_lookup.py](apps/api/tests/test_source_lookup.py), [test_api_integration.py](apps/api/tests/test_api_integration.py)는 입력/고정 오류·상태·서버 ID·CORS·비활성·실제 DB source 일치·잘못된/교체 ID·미지원 날짜·스키마 없는 연결 DB·모델 없는 source 조회를 검사한다. 실제 공식 개발 DB+NVIDIA를 TestClient HTTP로 실행해 질문200·source200·동일 quote·snapshot·UUID 일치를 별도 확인했다.

### 고정 진행 상태와 검증 완료 결과 SSE

[question_stream.py](apps/api/src/law_rag_api/question_stream.py)는 FastAPI 0.165의 내장
`EventSourceResponse/ServerSentEvent`를 사용한다. 별도 SSE 패키지·토큰 스트림은 없다.

```mermaid
flowchart TD
    Input["POST /questions/stream / JSON QuestionRequest"] --> Guard["stream_input dependency / 본문 검증 후·HTTP200 전 / AI live·Last-Event-ID 미사용 확인"]
    Guard -->|잘못된 입력·재연결 ID| Invalid["422 ErrorResponse invalid_request / 실행 없음"]
    Guard -->|disabled 또는 mock| Disabled["503 ErrorResponse ai_disabled / 실행 없음"]
    Guard --> Native["FastAPI 내장 SSE / text/event-stream / X-Accel-Buffering no / keepalive comment"]
    Native --> Bridge["요청별 EventSequence·크기8 queue / source producer task / 전체 transport295초"]
    Bridge --> Run["run_question on_event callback / 실제 execute290초·단계 슬롯2"]
    Run --> Callback["Event 계약 재검사 / UUID·연속 sequence / 진행 phase 단조 증가 / 최대4 progress +1 terminal"]
    Callback -->|위반| Protocol["invalid_response Failed / 현재 sequence의 다음 번호 / 이미 terminal이면 추가 생성 없음"]
    Callback --> Queue["nonblocking queue put / 전체 상태·모델 text를 담지 않음"]
    Queue --> Yield["ServerSentEvent / event 고정 이름 / id=UUID:sequence / data=검증 Event JSON"]
    Yield -->|progress| Native
    Yield -->|terminal| End["finish 검증 / 반복 종료 / 뒤따르는 이벤트 전송 없음"]
    Run -->|초기 제공자·설정 오류| Failure["고정 Failed / raw 상세 숨김 / 이미 terminal이면 교체 없음"]
    Run -->|반환됐지만 callback terminal 없음| Report["report terminal도 같은 UUID·sequence 검사 / 임의 진행 보충 없음"]
    Report --> Callback
    Bridge -.295초 만료.-> Timeout["진행 중 producer 취소 / Failed timeout / 재실행 없음"]
    Protocol --> Queue
    Failure --> Queue
    Timeout --> Queue
    End --> NormalClose["producer의 정상 자원 정리 await / aclosing으로 내부 생성기도 종료"]
    Native -. 프레임워크가 연결 종료·생성기 닫힘 감지 .-> Cancel["terminal 전이면 producer.cancel·await / 닫힌 소비자에 전송 없음"]
    NormalClose --> Cleanup["queue·task 요청 내 수명 종료 / 영속 replay·세션 없음"]
    Cancel --> Cleanup
```

- 진행은 accepted/retrieving/generating/validating의 metadata만 전달하고 생성 tokens·초안·중간 추론을 내보내지 않는다. 최종 Completed는 기존 원문·인용·공개 게이트 결과다. 오류는 HTTP 스트림 시작 후 고정 Failed로 전달하며 이미 보낸 HTTP200을 성공한 법률 답변으로 간주하지 않는다.
- HTTP200 전 입력/AI 비활성은 `PublicHTTPError`와 기존 ErrorResponse로 처리한다. `Last-Event-ID`가 있으면 재실행·replay를 하지 않고 거부한다. 클라이언트는 POST fetch를 사용하며 자동 재연결·자동 모델 재호출은 없다.
- SSE의 기본 no-cache가 민감한 최종 결과 정책을 덮지 않도록 [errors.py](apps/api/src/law_rag_api/errors.py)의 응답 시작 경계가 **모든 API의 Cache-Control을 단일 no-store로 확정**한다. 요청 UUID도 같은 곳에서 확정한다. FastAPI의 keepalive comment는 도메인 이벤트·순번에 포함하지 않는다.
- callback 계약을 재검사하고 단계가 되돌아가거나 중복되면 실패하므로 요청별 queue에 최대5개 데이터 이벤트만 들어간다. native SSE의 작은 전송 buffer와 함께 대기 메모리가 제한된다. 전송 consumer가 닫히면 producer를 종료·await하고 정상 terminal 뒤에는 provider 정리를 완료한다.
- 프레임워크 기본 연결 종료 처리를 사용한다. ASGI 버전과 write/keepalive 시점에 따른 감지 지연은 아래 단일 receive relay 수명 경계로 보완하고 JSON/출처 요청도 함께 정리한다.
- [test_question_stream.py](apps/api/tests/test_question_stream.py)는 실제 native SSE 프레임·UUID/id/순서·검증 전 본문 없음·첫 진행이 종료 전 도착·잘못된 producer·추가 terminal 차단·생성기 close·전체 timeout·입력/비활성/재연결 거부를 검사한다. 실제 로컬 Uvicorn→공식 개발DB→NVIDIA 경로에서 첫 진행18.8ms·최종12.5초·진행4개+completed1개·출처200/동일quote를 확인했다. 위의 웹 연결은 실제 브라우저까지 별도로 검증했다.
- 공식 계약: [FastAPI SSE](https://fastapi.tiangolo.com/tutorial/server-sent-events/). 설치된 SDK의 native 직렬화·keepalive·ASGI 정리 경계도 대조했으며 외부 문서의 도구 설치 지시는 실행 권한으로 취급하지 않는다.

### HTTP 연결 수명과 작업·세션·DB 정리

[request_lifetime.py](apps/api/src/law_rag_api/request_lifetime.py)의 ASGI `RequestLifetime`은
질문 JSON/SSE와 출처 경로에서 연결 종료를 실행 취소로 전달한다. CORS → ErrorBoundary →
RequestLifetime → FastAPI 순서이며 단일 ASGI reader를 사용한다.

```mermaid
flowchart TD
    Input["HTTP scope / 질문·출처 경로"] --> Managed{"관리 대상 경로인가"}
    Managed -->|아니요| Pass["기존 앱 그대로 / 상태·문서 경로의 불필요한 작업 없음"]
    Managed -->|예| Tasks["work task·receive relay·disconnect watcher / 메시지 queue 크기1"]
    Tasks --> Relay["receive는 relay 하나만 읽음 / 본문 bytes·more_body 그대로 전달 / bounded backpressure"]
    Relay -->|request body| Forward["FastAPI body parser 또는 native SSE listener가 queue로 읽음 / 중복 채널 reader 없음"]
    Forward --> App["질문 서비스·출처 조회·SSE 실행"]
    Relay -->|http.disconnect·receive 채널 실패| Disconnected["disconnect Event set"]
    App --> Send["send 경계 / 종료 관측 뒤 새 write 차단 / OSError는 ClientDisconnect"]
    Send -->|최종 body 전송 성공| Finished["response_finished true"]
    Send -->|write 실패| Disconnected
    Disconnected --> Completed{"최종 body를 정상 전송했는가"}
    Completed -->|아니요| Cancel["진행 중 work.cancel / await / 닫힌 연결에 별도 오류·terminal 응답 생성 없음"]
    Completed -->|예| Drain["이미 완료한 응답의 정상 정리 await / 뒤늦은 disconnect로 정리를 취소하지 않음"]
    App -->|정상 종료| Drain
    Tasks -. caller task 취소 .-> Parent["자식 취소·await 후 원래 CancelledError 전파"]
    Cancel --> Model["실행 경계→LangGraph→NVIDIA async HTTP 대기 취소 / SDK session finally close·last inputs 제거"]
    Cancel --> DB["진행 중 async SQL 취소·rollback/connection close / NullPool·엔진 dispose"]
    Model --> NoNext["다음 모델 호출·재시도·재생성 시작 없음 / 원격 NVIDIA 연산 중단까지 확정하지 않음"]
    DB --> NoNext
    NoNext --> Cleanup["work·relay·watcher 중 남은 task cancel / 모두 gather·await / 요청 내 메모리 해제"]
    Drain --> Cleanup
    Parent --> Cleanup
```

- body를 다른 코드가 읽기 전에 relay가 채널을 중재하며 메시지 1개만 buffer한다. 별도 polling이나 모델·DB 연결을 유지한 watcher가 없다. native SSE의 ASGI 버전에 따른 disconnect listener와도 같은 queue를 사용하므로 채널 reader 경쟁 없이 JSON·출처·SSE를 취소한다.
- 종료를 관측한 뒤 새 send는 차단하고 `ClientDisconnect`를 정상 연결 종료로 처리한다. 정상 최종 body 전송 직후 서버가 돌려주는 disconnect는 이미 끝난 작업의 정리를 중단시키지 않는다. 원래 호출 task의 취소는 자식들을 정리한 뒤 전파하며 모델 오류/법률적 답변 유보로 바꾸지 않는다.
- NVIDIA SDK 1.5.0은 로컬 async HTTP 세션을 닫고 응답 대기를 중단한다. 현재 어댑터는 별도 원격 cancel 요청을 전송하지 않는다. 원격 연산·크레딧 소비가 즉시 멈췄다는 보장은 없고, 요청의 출력 토큰·시간·재호출 상한은 유지한다. 이 한계를 가짜 cancel 성공이나 자동 대체 호출로 감추지 않는다.
- Psycopg는 asyncio 취소를 PostgreSQL 작업 취소로 전달한다. 취소 자체를 임의 쓰기의 미실행 증명으로 취급하지 않는다. 여기서 HTTP 출처/검색은 읽기 전용이고 모델 대기 전에 DB 트랜잭션을 종료한다. 계정 호출 슬롯의 짧은 승인 트랜잭션은 취소를 이유로 역으로 환불하거나 되돌리지 않는다.
- [test_request_lifetime.py](apps/api/tests/test_request_lifetime.py)는 본문 분할/긴 한글/공백 보존·disconnect·정상 EOF 뒤 정리·caller 취소·write 실패를 검사한다. [test_http_cleanup.py](apps/api/tests/test_http_cleanup.py)는 실제 TLS PostgreSQL과 고정 NVIDIA SDK(가짜 네트워크 세션)로 JSON/SSE ASGI2.3/2.4 종료 시 HTTP 세션 close·추가 생성 없음·모델 대기 중 DB 연결0·timeout 단일 실패·취소한 pg_sleep이 서버에 남지 않음·최종 연결0을 검증한다.
- DB 취소 계약: [Psycopg async interruption](https://www.psycopg.org/psycopg3/docs/advanced/async.html#interrupting-async-operations). 모델은 기존 [NVIDIA Ultra API](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/apireference)와 설치된 async SDK의 세션 정리 경계를 확인했다.

### 저장소 밖의 고정 평가 실행과 비공개 영수증

[evaluate.py](apps/api/src/law_rag_api/evaluate.py)는 수동 운영 명령이며 시작·배포·HTTP에서 실행되지 않는다.
[evaluation_inputs.py](apps/api/src/law_rag_api/evaluation_inputs.py)는 질문22개·rubric·정책의 ID/우선순위/필수 G와 hash를 검사한다.
[evaluation_runner.py](apps/api/src/law_rag_api/evaluation_runner.py)는 기존 검색 또는 질문 실행을 재사용하고,
[evaluation_records.py](apps/api/src/law_rag_api/evaluation_records.py)는 비밀값 없는 실행 식별과 제한된 응답 영수증을 저장한다.

```mermaid
flowchart TD
    CLI["evaluate CLI / retrieval 또는 answer / 선택 case·기준 clock·output"] --> Inputs["고정22건·rubric·정책 ID·hash·S=G 우선순위 검사 / 원래 요청 보존"]
    Inputs -->|잘못된 입력·중복/미등록 case·naive clock| Reject["고정 오류 / 모델·DB 호출 없음"]
    Inputs --> Dry{"dry-run인가"}
    Dry -->|아니요| Guard["Production·Preview 금지 / live·키·DB·선정 provider 규격 / 원격 개발 DB 명시 허용"]
    Guard -->|거부| Reject
    Dry -->|예| Private
    Guard --> Private["저장소 밖 새 폴더0700 / 기존 폴더·repo 내부 거부 / 파일0600·tmp+원자적 replace"]
    Private --> Identity["질문·근거·정책 hash / Git·의존성·모델/프롬프트·k·clock·상한·RPM / raw·키·DB URL 제외"]
    Identity --> Plan{"dry-run인가"}
    Plan -->|예| Planned["run.json / 계획·선택 ID만 / 모델0·DB0 / quality unreviewed"]
    Plan -->|아니요| Corpus["짧은 DB 읽기 / 공개 source 버전·snapshot·manifest·규격·분할 설정 / 날짜 승인과 구분 / 연결 반환"]
    Corpus -->|공유 DB 접근 실패| Failed["실행 실패·미시도 ID 보존 / 인증/키 오류 반복하지 않음"]
    Corpus --> Case["정해진 순서 / 답변 사례 사이 질문 간격 대기 / DB 연결 없음"]
    Case --> Mode{"실행 모드 / 사례60초 상한"}
    Mode -->|retrieval| Date["plan_search / 기본 질문은 출판 수집 기준일 / 날짜 추가 확인·미지원이면 모델0"]
    Date -->|검색 가능| Search["기존40RPM·query 임베딩1회 / 고정9종 선택·종류별 필터·통합 top6"]
    Search --> Raw["evidence_from_hit / 실제 순위 보존 / 정본 인용 구조 검사 / 생성 모델 없음"]
    Date -->|검색 안 함| Receipt
    Raw --> Receipt
    Mode -->|answer| Question["기존 run_question·LangGraph·인용/공개 gate / query1+생성1 / 기존 종료·자원 정리"]
    Question --> Metadata["선택적 관측 callback / 토큰·시간·검증 코드·제한된 정본 인용 좌표 / 초안·추론 없음"]
    Metadata --> Receipt["사례 JSON / 실제·예약 호출·단계 시간·실패·계획 결과 / 허용된 최종 응답 또는 검색 인용 / 의미 unreviewed"]
    Receipt --> Update["사례 파일·run.json 원자적 갱신 / 전체 계획·선택·실제 기록 ID 구분"]
    Update -->|다음 사례| Case
    Update -->|접근 거부·공유 한도 실패| Stop["남은 사례 재시도 없음 / 미시도는 성공으로 세지 않음"]
    Update -->|전체 종료| Final["실행 completed 또는 failed / 의미 수용은 unreviewed / 실제 측정과 의미 검토 구분"]
    Case -. caller 취소·timeout .-> Cancel["기존 SDK/DB finally 정리·취소 전파 / 부분 영수증·모르는 호출 수 null"]
    Cancel --> Partial["finally run.json cancelled/failed / 기존 완성 파일 보존 / 자동 재실행 없음"]
    Stop --> Final
    Failed --> Final
```

- LangSmith tracing을 명시적으로 끄며 외부 평가 업로드·새 서비스·유료 도구를 추가하지 않는다. `run_question`의 선택적 관측 callback은 사용량·검증 코드·정본 인용 위치를 전달한다. 원문 전문이나 생성 초안을 전달하지 않는다. 기존 HTTP는 callback을 전달하지 않으며 공개 응답·검증 정책을 바꾸지 않는다.
- 검색 모드는 생성/의미 평가와 구분한다. 날짜 추가 확인 계획을 실제 생성 답변으로 바꾸지 않으며 원래 질문·미입력 사실을 보존한다. 답변 모드는 기존 실행·질문 시작 간격·제공자 제한을 사용하고 실패를 다른 사례로 숨겨 재호출하지 않는다.
- 비공개 산출물에는 필요한 제한된 인용/최종 답변만 있고 raw 전체·비밀값·개인정보·중간 추론을 남기지 않는다. 출력에는 고정 ID·상태·오류·건수·시간과 운영자용 산출물 위치만 나온다. 실패·취소에는 부분 기록과 아직 실행하지 않은 사례를 보존한다. `quality_acceptance=unreviewed`이며 완료 상태·정상 프로세스 종료만으로 품질을 승인하지 않는다.
- [test_evaluation_runner.py](apps/api/tests/test_evaluation_runner.py)는 원래 요청 보존·입력/우선순위 변조 거부·네트워크 없는 dry-run·폴더/파일 권한·실제 DB와 기존 그래프·사용량·오류 비식별화·공유 접근 실패 중단·취소 기록을 검사한다. 집계/의미 검토/비교는 후속 평가 단위다.

### 평가 영수증의 오프라인 집계·명시적 의미 검토·비교

[report_evaluation.py](apps/api/src/law_rag_api/report_evaluation.py)는 DB·모델·외부 서비스를 호출하지 않는다.
[evaluation_report.py](apps/api/src/law_rag_api/evaluation_report.py)는 고정 입력과 실행 영수증의 관계를 검사하고,
[evaluation_reviews.py](apps/api/src/law_rag_api/evaluation_reviews.py)는 명시적인 검토를 정확한 실행/사례 bytes에 연결한다.

```mermaid
flowchart TD
    CLI["report_evaluation / 저장소 밖 평가 폴더 / reviews·compare·template 선택"] --> Read["run.json·사례 파일 각각2MiB 상한 / typed 재검사 / ID·모드·상태·실제 파일 집합·clock / 읽는 동안 manifest 불변"]
    Read -->|불일치·누락·중복·불능 수치·원본 오류 문자열| Reject["고정 오류 / 실패를 제외한 정상 표본으로 집계하지 않음"]
    Read --> Input["고정 입력/rubric/정책 hash·필수22건 대조"]
    Input --> Template{"새 검토 template인가"}
    Template -->|예| Pending["실행 manifest·사례 SHA256 / 모든 차원·G01~06 unreviewed / 기존 검토 덮지 않음"]
    Template -->|아니요| Review["명시적 reviews 선택 / run ID·manifest hash·입력 hash·사례 hash / 검토자 종류·timezone 시각·이유·실제 인용 ID"]
    Review -->|다른 실행·변경된 응답·가이드라인 누락·근거 없는 체크| Reject
    Review --> Auto["실행 결과·후보 상태 일치 진단 / 기준일·출처·코퍼스 identity / typed 인용 및 실행 당시 raw 검사 코드 / 의미와 구분"]
    Auto --> Manual["주장 뒷받침·적용/사실·쉬운 설명·G01~06 별도 행렬 / 미검토·비평가를 pass로 바꾸지 않음"]
    Manual --> Counts["계획·선택·실제 시도·미시도·실패·취소·미준비 / 전체 분모 보존 / 빈 분모 null"]
    Counts --> Usage["알려진/모르는 실제·예약 호출 / 생성 토큰과 미확인 임베딩 토큰 구분 / n·p50·nearest-rank p95 / 실패 시간 별도 / 미확인 금액 null"]
    Usage --> Gate["필수 사례/구조/의미 검토 부족은 not_ready / 실패·범위/날짜·명시적 의미/G 위반은 fail / 평균 상쇄 없음"]
    Gate --> Summary["비공개 summary.json / 사례별 상태·고정 오류·측정치 / 인용문·모델 본문·검토 메모 제외"]
    Summary --> Compare{"이전 실행 비교를 요청했는가"}
    Compare -->|아니요| Done["운영자에게 고정 건수·판정·파일명만 출력"]
    Compare -->|예| Basis["같은 입력/정책·모드·한국 기준일인지 검사 / 다른 identity 필드 공개 / 원래 metadata 값·본문은 제외"]
    Basis -->|다름| Incompatible["input_compatible false / 사례 수치 차이 단정 없음"]
    Basis -->|같음| Delta["사례별 전후 결과·오류·검토 변화 / 사용량·시간 비교 / 변경 효과의 통제 실험이라고 주장하지 않음"]
    Incompatible --> File["comparison.json / 기존 정본 영수증·검토 파일 보존"]
    Delta --> File
    File --> Done
```

- 인용의 자동 검사는 wire/좌표 구조와 **실행 당시 보관 원문 검증 영수증**을 확인한다. 집계기가 원문 DB를 새로 읽어 독립 검증했다고 표시하지 않는다. 정본 인용은 선택적인 비공개 `cited_items`에 저장하며 API 공개 응답에는 추가하지 않는다. 실제 source/version/snapshot/manifest가 실행 시작 identity와 달라지면 비교 조건 변경을 드러낸다.
- 의미 검토는 생성하지 않는다. 검토 template도 미검토 상태이며 다른 실행·변경된 사례에 재사용할 수 없다. `pass`는 해당 고정 응답의 명시적 검토 범위에 대한 판정이며 전문가 인증·일반 법률 정확도 수치가 아니다. 현재 승인 gold가 없으므로 gold recall은 null이고 후보 대응 측정은 후속 기준선 작업이다.
- [test_evaluation_report.py](apps/api/tests/test_evaluation_report.py)는 실패 분모·빈 통계·미확인 호출/토큰·구조/의미 분리·검토 hash/이유/가이드라인/인용 연결·G 위반 비상쇄·누락/고아 영수증·잘못된 snapshot/clock·비교 조건·비식별 출력·원자적 쓰기 실패의 기존 파일 보존을 검사한다.

## 7. 검증 근거와 현재 미구현 영역

| 검증                                                    | 근거                                                                                   |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| 공개 URL·Supabase 키 형식·비밀값 제외                   | [env.test.ts](apps/web/tests/env.test.ts)                                              |
| HTTP 실패·계약 오류·취소·DB 상태 구분                   | [health.test.ts](apps/web/tests/health.test.ts)                                        |
| 설정 우선순위·안전 기본값·Preview 거부·CORS origin 검증 | [test_settings.py](apps/api/tests/test_settings.py)                                    |
| 생존·준비 상태·404·CORS 허용과 거부                     | [test_health.py](apps/api/tests/test_health.py)                                        |
| TLS·읽기 전용 SELECT·오류·Engine 정리                   | [test_database.py](apps/api/tests/test_database.py)                                    |
| 질문·근거·답변 계약·범위·인용 구조 | [test_contracts.py](apps/api/tests/test_contracts.py) |
| 대표 검사                                               | 루트 `npm run check`, `npm run format:check`; 명령 정본은 [package.json](package.json) |

검사 목록과 테스트 수는 구현 변화에 따라 갱신한다. 수동 브라우저·배포 확인을 자동화된 테스트라고 표시하지 않는다.

아래 항목은 **선정 또는 계획 상태이며 실행 흐름에 아직 없다**.

제품 범위와 답변 정책은 [Linear 태양광 법률 지원 범위·답변 정책](https://linear.app/zigu2357/document/a781a288b071)이 정본이다.
일반 사용자의 자가소비·소규모 발전사업을 모두 대상으로 하며, 아래 기능은 이 정책의 기준일·사실 확인·근거 부족·범위 밖·시스템 실패 구분을 따르도록 구현한다.

- 고정 평가셋의 검색/인용/의미적 품질 기준선. 평가 기준은 [Linear 정본](https://linear.app/zigu2357/document/89cd6e310926)과 [quality-policy.json](apps/api/evaluation/quality-policy.json)에 정의했고, 실행기와 오프라인 집계·검토 연결/비교는 구현했고, 전체 기준선·실제 의미 검토·수용은 아직 완료하지 않았다. 보관 원문 인용·공개 정책·LangGraph·실행 경계·검색/생성 조립·질문/출처 최종 HTTP는 구현했다.
- 오류·한도·복구 안내와 모바일/접근성 최종 점검. 인용 선택의 실제 원문·버전 확인 패널은 연결했다. 질문·실제 SSE 진행/취소·최종 답변·원문 보존·중복 방지·요청별 결과 격리는 연결했다. 단일 질문의 실제 브라우저→로컬 API→로컬 PostgreSQL/NVIDIA→답변 표시도 확인했다.
- 검색·공통 근거 묶음과 질문 API 연결. 근거 묶음 변환 자체는 구현했다. 원문 수집·정규화·청크·pgvector·NVIDIA 임베딩·수동 인덱싱·원자적 검색 전환·기준일 검색은 구현했다. 저장 전 실패 상태의 영속 실행 이력·자동 수집/인덱싱 스케줄러는 없다.
- 대화 기록의 질문 실행 연결·맥락 선택·인터넷 도구·사람 확인·영속 중단과 재개. 익명 소유권·대화 조회·기억 계약 및 평가 입력은 뒤 Project 2 절에 구현했다.
- 계정의 잔여 무료 크레딧·reset 시각 자동 조회는 없다. NVIDIA_RPM 설정·고정 오류/재시도 계약·공유 cooldown은 구현했고 자동 모델/유료 fallback은 없다.

이 기능들을 구현하면 해당 코드의 정상·실패·경계 경로를 본문의 그림과 근거 표에 추가하고 이 목록에서 구현 상태를 갱신한다.


## Project 2 — 대화 기록의 영속 스키마 (RAG-109)

`0011`은 명시적 Alembic 실행만으로 적용하며 앱 시작·배포에서 자동 적용하지 않는다. 사용자 결정에 따라 보관 만료·비활동 삭제는 없다. 원문과 최종 실행 기록은 `chat`, 법률 근거 정본은 기존 `legal`/`retrieval`이 소유한다. 아직 HTTP 저장 경로나 그래프 checkpoint와 연결하지 않았다.

```mermaid
flowchart TD
    CLI["운영자의 명시적 Alembic 실행 / Production 기존 확인 유지"] --> Migration["0010 → 0011 / 비공개 chat 스키마 / 실패 시 트랜잭션 rollback"]
    Migration --> Owners["owners / UUID·고유 SHA-256 digest / 원문 토큰·만료일 없음"]
    Owners -->|소유자 FK| Conversations["conversations / 소유자·생성 시각 / 소유자별 조회 인덱스"]
    Conversations -->|대화 FK| Messages["messages / 양수 순번·대화별 순번 유일 / user 또는 assistant·JSON 원문"]
    Messages -->|같은 대화의 user 메시지 FK| Runs["runs / 요청UUID·한 입력당 실행1개·시작 시각·실행 상태"]
    Messages --> Immutable["원문 UPDATE 거부 / 정정은 후속 사실 이력에서 관리"]
    Runs --> State{"실행 상태"}
    State -->|running| Active["종료 시각·종료 이벤트 없음"]
    State -->|completed·failed·cancelled| Terminal["시각 순서·동일 request_id·종료 event 종류 검사 / 최종 결과 재기록 거부"]
    Owners -->|명시적 삭제| Delete["대화·메시지·실행 FK cascade / 트랜잭션 실패 시 원본 유지"]
    Migration --> Protect["스키마·함수·테이블 PUBLIC/anon/authenticated 권한 회수 / 테이블 RLS·공개 정책 없음"]
    Migration --> Down["명시적 downgrade / chat만 제거 / 법률 정본·다른 schema 유지"]
```

근거: [0011_conversation_records.py](apps/api/migrations/versions/0011_conversation_records.py), [실제 PostgreSQL 무결성·삭제·downgrade 검사](apps/api/tests/test_conversation_schema.py). 자격정보 발급·소유권 검증은 아래 RAG-108에 구현했다. 대화 API(RAG-110), 사실(RAG-115·116), checkpoint(RAG-144·145)는 후속 구현이다. 테이블 소유자인 서버 역할의 접근은 후속 API가 소유자 조건으로 제한한다. RLS만으로 애플리케이션 사용자 구분이 구현됐다고 주장하지 않는다. 대기 중 HTTP·DB 자원을 유지하는 구조나 외부 서비스를 추가하지 않았다.


## Project 2 — 무만료 익명 자격정보 경계 (RAG-108)

발급·조회·폐기 API는 기존 대화 UUID와 별개인 bearer로 소유권을 확인한다. 토큰 원문은 발급 응답에만 반환하며 서버에는 SHA-256 digest만 저장한다. 로그인·다른 기기 이전·분실 복구·시간 기반 만료는 없다. 브라우저 저장소 연결과 대화 CRUD는 후속 RAG-110·113에서 구현한다.

```mermaid
flowchart TD
    HTTP["1KiB 제한 / POST anonymous-owners 또는 current/discard"] --> Origin["명시 WEB_ORIGIN·JSON 검사 / 누락·null·미허용 Origin 거부"]
    Origin --> Issue{"발급 / 폐기"}
    Issue -->|발급| New["기존 Authorization 헤더 있으면409 / 32바이트 무작위 토큰 생성"]
    New --> Insert["DB에는 SHA-256 digest만 INSERT / 응답 전 commit"]
    Insert --> Credential["201 토큰 단1회 JSON / no-store / 쿠키 없음"]
    Issue -->|폐기| Digest["Bearer 형식 검사 / digest 계산 / 형식 오류401"]
    Digest --> Delete["같은 digest 소유자 DELETE / FK cascade / 한 트랜잭션"]
    Delete --> Success["commit 후204 / 이미 폐기된 digest의 재시도도204"]
    Get["GET anonymous-owners/current / Cookie 권한 없음"] --> Header["누락·잘못된 Bearer401 / DB 연결 전 검사"]
    Header --> Owner["digest로 owner 조회·FOR KEY SHARE / 없으면401"]
    Owner --> Info["owner UUID만 반환 / 자격정보 미반환"]
    Owner --> Scoped["require_owned_conversation / 동일 owner·conversation FK 확인 / 타 소유자와 미존재 모두404"]
    Insert -->|DB 실패| Fail["rollback / 고정503 / 원문·자격정보·DB 오류 미노출"]
    Delete -->|DB 실패| Fail
    Owner -->|DB 실패| Fail
    HTTP --> Lifetime["RequestLifetime / 연결 종료 시 취소·await 정리"]
    Lifetime --> Cleanup["DB context 종료·engine dispose / 대기 트랜잭션 없음"]
    Credential --> Cleanup
    Success --> Cleanup
    Info --> Cleanup
    Fail --> Cleanup
    CORS["CORS / 명시 origin·Authorization·Content-Type 허용 / allow_credentials=False"] --> HTTP
```

근거: [anonymous_ownership.py](apps/api/src/law_rag_api/anonymous_ownership.py), [main.py](apps/api/src/law_rag_api/main.py), [request_lifetime.py](apps/api/src/law_rag_api/request_lifetime.py), [실제 DB/API 검사](apps/api/tests/test_anonymous_ownership.py). 소유권 잠금은 명시적 폐기와 저장의 경합을 직렬화하며 HTTP 종료 전에 트랜잭션을 닫는다. 후속 실행·재개는 모델 호출 동안 이 잠금을 유지하지 않고 저장 전에 다시 검사해야 한다. 폐기는 현재 chat 기록만 정리하며 후속 사실/checkpoint는 이 소유권 삭제 경계에 연결한다. 법률 근거·기존 질문 API의 권한·AI 활성화 정책은 변경하지 않는다.

## Project 2 — 소유자별 대화 조회 (RAG-110)

대화 생성·목록·상세는 모두 익명 bearer 검증을 거친다. 이 경로는 저장된 원문과 실행 상태만 반환하며 새 법률 답변·모델 호출·대화 요약을 실행하지 않는다.

```mermaid
flowchart TD
    Create["POST /conversations / 1KiB·빈 JSON·허용 Origin"] --> Auth["Bearer → digest → 소유자 FOR KEY SHARE / 없으면401"]
    List["GET /conversations / limit1~50·cursor최대512자"] --> Cursor["Base64 JSON·종류·시각·UUID·정수 계약 검사 / 잘못되면422"]
    Detail["GET /conversations/UUID / limit1~50"] --> Cursor
    Cursor --> Auth
    Auth -->|생성| Insert["같은 소유자의 대화 INSERT / commit 후201"]
    Auth -->|목록| OwnerCursor["커서 owner·실재 앵커 시각/UUID 검사 / 불일치422"]
    OwnerCursor --> Keyset["소유자 WHERE 강제 / 생성 시각·UUID 내림차순 / limit+1"]
    Keyset --> Page["최대limit개·다음 cursor 또는 null / 빈 목록200"]
    Auth -->|상세| Owned["owner·conversation 동시 검사 / 타 소유자·미존재 동일404"]
    Owned --> Position["메시지 커서 owner·conversation·bigint 범위·실재 순번 검사 / 불일치422"]
    Position --> Watermark["첫 페이지에서 최대 메시지 순번 고정 / 이후 추가는 새 조회에서만 포함"]
    Watermark --> Messages["대화 WHERE·ordinal 범위 / 순서대로limit+1 / 같은 입력의 실행 상태 LEFT JOIN"]
    Messages --> Stored["원문 payload·시각·실행ID/상태 / 다음 cursor 또는 null"]
    Insert --> End["DB 트랜잭션·engine 정리 / no-store"]
    Page --> End
    Stored --> End
    Auth -->|DB 실패| Fail["고정503 / 원문·자격정보 미노출 / 기존 기록 유지"]
    Fail --> End
    Create -->|연결 종료| Cancel["RequestLifetime 취소·await 정리"]
    Detail -->|연결 종료| Cancel
    List -->|연결 종료| Cancel
    Cancel --> End
```

근거: [conversation_routes.py](apps/api/src/law_rag_api/conversation_routes.py), [페이지 안정성·소유권·원문 검사](apps/api/tests/test_conversation_routes.py). 커서는 조회 위치이며 접근 권한이 아니다. 다른 소유자의 커서로 WHERE 조건을 바꾸지 못한다. 원문 메시지 순번은 SSE 이벤트 순번과 별개다. 질문 실행 기록 연결·멱등성·화면 연결은 RAG-111·112·113에서 구현한다.


## Project 2 — 기억의 원문·확인·버전 계약 (RAG-115)

원문은 변경할 수 없는 `chat.messages`가 소유한다. `OriginalRecord`와 `MemorySource`가 같은 대화의 원문 JSON 경로·역할·문자 위치·정확한 인용을 추적한다. 기억은 법률 근거 타입이 아니며 확인된 사용자 사실도 법률 정본·기준일·인용 검증을 대신하지 않는다.

```mermaid
flowchart TD
    Original["messages / 원래 user 또는 assistant 발언 / UPDATE 금지"] --> Source["MemorySource / message ID·role·JSON 경로1~8·원문 문자 위치·quote 최대2000자"]
    Source --> Typed["MemoryVersion / 대화·fact_key·값·kind·상태·버전·정정 전 버전"]
    Typed --> Python["Pydantic / 길이·역할·확인 증거·연속 버전 검사 / verify_original 원문 역추적"]
    Python --> DB["0012 chat.memory_versions / 명시적 migration / 비공개·RLS"]
    DB --> Provenance["DB trigger / 원문 JSON 문자열·경로·부분문자열 직접 대조 / 같은 대화·역할 FK"]
    Provenance --> State{"기억 상태"}
    State -->|unconfirmed_information| User["원문 user / 미확인 / 자동 확정 금지"]
    State -->|model_inference| Model["원문 assistant / 미확인 / 추론 출처 유지"]
    State -->|confirmed 또는 retracted| Proof["같은 대화 user 확인 메시지 FK 필수 / assistant로 확인 불가"]
    Proof --> History["정정은 새 버전 INSERT / 직전 버전 FK / 같은 version 충돌로 중복 삽입 차단"]
    History --> Guard["fact_key 변경·확인 후 미확인 역행·폐기 후 부활·이전 확인 재사용 거부"]
    Guard --> Immutable["기존 버전 UPDATE 거부 / 원문과 과거 값 보존"]
    DB -->|잘못된 근거·전이·버전| Reject["트랜잭션 실패 / 기존 자료 유지"]
    DB -->|소유자 명시적 폐기| Cascade["대화·원문과 함께 기억 이력 FK cascade / 자동 만료 없음"]
```

근거: [memory_contracts.py](apps/api/src/law_rag_api/memory_contracts.py), [0012_memory_versions.py](apps/api/migrations/versions/0012_memory_versions.py), [타입·실제 DB 검사](apps/api/tests/test_memory_contracts.py). 이 계약은 원문과 모델 추론을 사용자 확인으로 자동 바꾸지 않는다. 실제 확인/정정 요청은 아래 RAG-116의 소유권·기대 버전 검사 및 새 사용자 확인 메시지 저장 경계에 연결했다. 현재 질문에 필요한 기억 선택은 RAG-117·121에서 구현한다.

## Project 2 — 고정 다중 턴 평가 입력 (RAG-120)

6개 시나리오·37턴을 S05→S02, B05→B02 순서로 준비했다. 생략 질문·정정·주제 변경·추론 경계·불확실한 날짜·긴 대화를 다룬다. 매 턴의 실제 사용자 확인과 확인 사실/출처 턴, 미입력 null, 선택 문맥, 기대 추가 질문, 금지 행동을 분리한다.

```mermaid
flowchart LR
    File["evaluation/multiturn.json / 최대256KB"] --> Load["load_multiturn / 고정 타입·원본 우선순위·G01~G06 검사"]
    Load --> Replay["턴별 명시적 user_confirmation 재생 / 사실·출처 턴 일치 검사"]
    Replay --> Context["선택 문맥은 현재 확인 사실의 부분집합 / 정정 전 값·추정·미확인 값 금지"]
    Context --> Draft["구조 통과 / semantic_acceptance=unreviewed 유지 / 모델 호출0회"]
    Load -->|입력·크기·타입 실패| Fail["고정 오류 / 원문 미출력"]
    Replay -->|확인/출처·G 누락| Fail
    Context -->|과거 값·미확인 정보 혼입| Fail
```

근거: [multiturn.json](apps/api/evaluation/multiturn.json), [multiturn_evaluation.py](apps/api/src/law_rag_api/multiturn_evaluation.py), [변형 반례 검사](apps/api/tests/test_multiturn_evaluation.py). 법률 정답·의미 정확성 평가는 이 입력 검사에 포함하지 않는다. 실제 선택기·답변 연결·평가 실행은 RAG-121·123·124에서 구현하고 Project 1의 검토된 검색/내용 평가를 재사용한다.


## Project 2 — 고정 SDK 도구 호출 호환성 검사 (RAG-132)

운영 질문 경로와 분리된 내부 수동 CLI다. 도구 선택 결과는 합성 데이터로만 응답하며 실제 인터넷 조회나 법률 답변을 실행하지 않는다. 고정 모델·SDK의 비민감 실호출3회에서 직접 tool calling·한국어 인자·call ID/결과 대응·none을 검증했다. 법률/도구 실행 품질 수용은 별개다. 기존 답변 생성·모델·의존성·DB schema를 변경하지 않는다.

```mermaid
flowchart TD
    Operator["python -m law_rag_api.nvidia_tool_probe --live"] --> Config["development·AI_MODE live·배포 환경 아님·고정 모델/URL·키·DB 설정 검사"]
    Config -->|실패| Fixed["고정 오류 코드 / 원문·키·모델 응답 출력 없음"]
    Config -->|성공| Engine["기존 ProviderBudget / 동일 DB·계정 슬롯 공유 / migration·setup 없음"]
    Engine --> Gate["최대120초 전체 / 각 요청110초·SDK100초 / 모델 최대3회·각256토큰 / 재시도 없음"]
    Gate --> Admit["호출 전 공유 예산 슬롯 확보 / 대기 전 DB 트랜잭션 종료"]
    Admit -->|사용 불가·시간 초과| Fixed
    Admit --> Bind["SDK1.5.0 bind_tools / 한국어 ProbeSearch schema·강제 선택 또는 none"]
    Bind --> Request["저수준 async 요청 / invoke tracing·자동 fallback 없음"]
    Request --> Validate["원시 model·단일 choice·finish·도구 이름·ID·strict 인자 검증 / SDK 매핑 대조"]
    Validate -->|첫 요청| Result["ToolMessage의 동일 call ID / 실제 검색 없는 합성 결과"]
    Result --> Gate
    Validate -->|도구 결과 응답 후| None["별도 none 선택 검사"]
    None --> Gate
    Validate -->|총3회 통과| Receipt["고정 통과 항목·호출 수·실행 도구0개만 출력"]
    Validate -->|잘못된 응답| Fixed
    Request -->|429| Defer["기존 공유 cooldown에 Retry-After 반영 / 재시도 없음"]
    Defer --> Fixed
    Request -->|실패·시간 초과| Fixed
    Gate -->|사용자 취소| Cancel["취소 전파 / 후속 요청 없음"]
    Receipt --> Cleanup["매 요청 SDK last_inputs/response 제거 / SDK 세션·DB engine 정리"]
    Fixed --> Cleanup
    Cancel --> Cleanup
```

근거: [nvidia_tool_probe.py](apps/api/src/law_rag_api/nvidia_tool_probe.py), [합성 검사](apps/api/tests/test_nvidia_tool_probe.py), [공유 예산](apps/api/src/law_rag_api/provider_budget.py). 검증 CLI는 법률 의미 정확성이나 실제 도구 실행 품질의 수용 검사를 대신하지 않는다. 원격 제공자의 연산 취소·과금 중단은 보장하지 않는다.

## Project 2 — 사용자 사실 확인·정정·철회 (RAG-116)

확인 상태는 모델이 제출하지 못한다. 제안 API는 원문 역할과 정확한 인용을 검증해 미확인 정보만 만들고, 변경 API는 인증된 사용자의 명시적 요청과 기대 버전으로 새 확인 기록·새 기억 버전을 함께 저장한다.

```mermaid
flowchart TD
    Post["POST conversations/UUID/memories 또는 memory/changes / 최대16KiB"] --> Input["Origin·JSON·타입·확인/수정/철회와 값의 조합 검사"]
    Input --> Owner["Bearer 소유자 KEY SHARE / 대화 소유권과 FOR UPDATE를 한 번에 확보"]
    Owner -->|제안| Proposal["같은 대화의 원문·role·JSON 위치/quote 검증 / 사용자 원문 또는 모델 추론만 미확인 저장"]
    Owner -->|변경| Latest["같은 대화의 최신 버전 / 미존재404 / 기대 버전·폐기 상태·중복 확인 검사"]
    Latest -->|충돌| Conflict["409 state_conflict / 자동 재시도 없음 / 최신 내용 확인 안내"]
    Latest -->|유효| Proof["대화 잠금 안에서 다음 메시지 순번 배정 / 새 user 확인 action·value 기록"]
    Proof --> New["확인: 원문 출처 유지 / 수정: 새 사용자 입력 위치로 연결 / 철회: 과거 값 보존"]
    New --> Append["새 memory version INSERT / DB 확인·원문·연속 버전 제약 / 과거 메시지·기억 UPDATE 없음"]
    Proposal --> Commit["트랜잭션 commit 후 검증된 기억 반환 / no-store"]
    Append --> Commit
    Proof -->|저장 실패| Rollback["원자적 rollback / 새 확인 메시지도 제거 / 기존 원문·기억·입력 유지"]
    Append -->|저장 실패| Rollback
    Read["GET memory/history / 소유권·limit1~50·버전 범위"] --> History["이력 오름차순·첫 조회 최대 버전 고정 / 다음 after_version"]
    Owner -->|타 소유자·미존재| Missing["동일404 / 다른 대화 원문·기억 혼입 거부"]
    Post -->|연결 종료| Cancel["RequestLifetime 취소 / DB context rollback·engine 정리"]
    Commit --> Close["HTTP 종료 / DB·모델 대기 없음"]
    History --> Close
    Rollback --> Close
    Conflict --> Close
    Missing --> Close
    Cancel --> Close
```

근거: [memory_records.py](apps/api/src/law_rag_api/memory_records.py), [memory_routes.py](apps/api/src/law_rag_api/memory_routes.py), [경쟁·실패 주입 검사](apps/api/tests/test_memory_routes.py), [웹 충돌 오류 경계](apps/web/src/api/http.ts). 한 대화의 변경은 대화 잠금으로 짧게 직렬화하므로 순번과 기대 버전을 함께 검증한다. 잠금 승격 교착을 피하려고 쓰기 요청은 처음부터 대화 FOR UPDATE를 사용한다. 모델 호출이나 사용자 대기를 트랜잭션 안에서 수행하지 않는다. 질문·SSE 종료 이벤트의 FailureCode는 확장하지 않고 HTTP 오류에만 state_conflict를 추가했다. 최신 사실의 선택은 아래 RAG-117에 구현했고 화면은 RAG-118 후속이다.


## Project 2 — 현재 기억과 확인 사실 선택 (RAG-117)

조회는 `memory_id`마다 가장 높은 버전을 먼저 선택한 뒤 상태를 검사한다. 상태를 먼저 필터링해 철회·정정 전의 오래된 확인 값을 되살리지 않는다. 사용자 화면용 활성 목록은 미확인 정보·모델 추론의 상태를 그대로 반환하고, 후속 문맥용 선택은 확인된 사실만 반환한다.

```mermaid
flowchart TD
    Scope["API 또는 신뢰된 호출자 / 소유권 검사·대화 잠금"] --> Latest["같은 conversation WHERE / memory_id별 최신 version 우선"]
    Latest -->|활성 목록 GET memories| Active["철회 제외 / 미확인·추론·확인 상태 보존 / limit1~50·실재 after ID 검사"]
    Active --> Page["UUID 순서·다음 after_memory_id / 원문·버전 포함 / no-store"]
    Latest -->|내부 현재 사실 조회| Confirmed["최신 status=confirmed만 / 최대101개 조회"]
    Confirmed --> Count{"100개 초과"}
    Count -->|예| Limit["limit_exceeded / facts 빈 목록 / 일부만 완전한 기억처럼 제공하지 않음"]
    Count -->|아니요| Group["fact_key별 정확한 값 비교"]
    Group -->|서로 다른 값| Ambiguous["해당 키 사실 제외 / ambiguous_fact_keys / 사용자 정정 필요"]
    Group -->|동일 값| Fact["최신 확인 출처1개 / 과거 버전·미확인 추론 제외"]
    Ambiguous --> Result["ready는 조회 완전성 / 법률 근거·의미 정확성 승인 아님"]
    Fact --> Result
    Page --> Close["DB 트랜잭션·engine 종료 / 대기·모델 호출 없음"]
    Result --> Close
    Limit --> Close
```

근거: [current_memory.py](apps/api/src/law_rag_api/current_memory.py), [memory_routes.py](apps/api/src/law_rag_api/memory_routes.py), [정정·철회·충돌·상한·페이지 검사](apps/api/tests/test_current_memory.py). 현재 질문의 관련성·주제 변경·문맥 예산은 RAG-121·122에서 추가로 제한한다. 확인된 기억도 현재 법률 근거로 사용하지 않는다.

## Project 2 — 사람 확인 내용과 응답 바인딩 (RAG-139)

사실 확인·중요 판단·조사 방향의 코드 계약이다. 실제 HTTP 확인/재개·영속 대기·dialog는 아직 연결하지 않았다. 계약의 저장 JSON과 API/화면 DTO 예시는 [Linear 정본](https://linear.app/zigu2357/document/23600e86246d)에서 같은 합성 요청·hash로 검증했다.

```mermaid
flowchart TD
    Input["ConfirmationRequest / 서버 owner·conversation·execution·state version"] --> Type["고정 kind·조사방향 / 사실 키·값/버전·기준일·자료 version/snapshot/hash"]
    Type --> Bound["canonical 요청·계약 버전·실제 next action/표시 문구 SHA-256"]
    Bound --> JSON["JSON round trip / 동일 바인딩"]
    Bound --> View["confirmation_view / 사용자 문구·사실·선택·다음 행동 / 닫힌 상태 응답 없음"]
    Response["ConfirmationResponse / ID·기대 버전·표시 hash·confirm/edit/reject"] --> Resolve["resolve_confirmation / 인증된 actor owner·현재 상태/사실/자료 snapshot·서버 시계"]
    Bound --> Resolve
    Resolve -->|다른 소유자·stale·hash 변경·만료·이미 처리| Stop["고정 실패 / 다음 행동 없음"]
    Resolve -->|confirm| Allow["코드가 정한 다음 행동만 / 사실 반영·법률자료 조사·제시한 조사방향"]
    Resolve -->|edit| Edit["허용된 사실/방향만 수정 / next_action=null / 재검증·새 확인 필요"]
    Resolve -->|reject| Reject["rejected / next_action=null"]
    Type --> NoExternal["외부 제출·계약 action·임의 tool 이름 없음 / 법률 정확성 승인 아님"]
    JSON -.-> Future["미연결: RAG-145 영속 대기·146 소유권/재개·148 실행권·140 interrupt·142 dialog"]
    Allow -.-> Future
    Edit -.-> Future
    Reject -.-> Future
```

근거: [confirmation_contracts.py](apps/api/src/law_rag_api/confirmation_contracts.py), [변경·소유권·만료·JSON/UI 예시 검사](apps/api/tests/test_confirmation_contracts.py). 해시는 인증을 대신하지 않는다. 사실 정정 API 호출만으로 실행 확인·재개를 승인하지 않는다. 선택한 expires_at이 없으면 자동 TTL은 없지만 사실·자료·상태 변경 검증은 항상 수행한다. 모델/외부 문서의 텍스트를 실행 권한으로 취급하지 않는다.

## Project 2 — 질문 실행의 원문과 최종 기록 (RAG-111)

`/questions`와 `/questions/stream`에 선택적 `conversation_id`를 연결한다. 대화를 지정한 요청만 JSON·Origin·Bearer 소유권 검사를 거쳐 기록하며, 기존 대화 없는 요청의 계약은 유지한다. 원래 질문 DTO에 내부 식별자·자격정보를 추가하지 않는다.

```mermaid
flowchart TD
    Input["JSON 또는 SSE 질문 / conversation_id 선택"] --> Scope["대화 지정 시 Origin·JSON·Bearer 소유권 확인"]
    Scope --> Begin["최대5초 tx / 대화 FOR UPDATE / 다음 원문 순번·running 실행 INSERT"]
    Begin --> Commit["입력 commit / DB 연결·잠금 종료 / 서버 기준시각 고정"]
    Commit --> Run["기존 run_question / 전송295초 안에 실행최대290초·저장5초 예약 / 기존 호출수 상한"]
    Run --> Progress["타입·순번·phase 검증 / progress만 즉시 전달 / 초안 저장 없음"]
    Run --> Terminal["검증된 completed·failed·cancelled 하나 선택 / 아직 공개 안 함"]
    Terminal --> Save["최대5초 tx / 소유권 재검사·대화 잠금 / assistant 최종 이벤트와 실행 상태 원자적 저장"]
    Save -->|commit 확인| Publish["JSON 상태코드 또는 SSE 최종 이벤트 공개"]
    Save -->|실패| NoSuccess["고정 저장 오류 / 완료 공개 금지 / 기존 입력 유지"]
    Progress --> Disconnect["클라이언트 종료 / 생산자 취소·await / 닫힌 연결에 추가 출력 금지"]
    Disconnect --> Cleanup["최대5초 DB 정리만 취소 범위에서 보호 / 이미 선택한 최종 결과 또는 취소 기록"]
    NoSuccess --> Cleanup
    Cleanup -->|DB 불확실·소유자 폐기| Pending["원문 유지·running 가능 / 성공 위조·소유자 재생성 없음 / RAG-149 복구 대상"]
    Scope -->|인증·소유권 실패| Reject["401/404 / 원문·실행·모델 호출 없음"]
    Begin -->|실패| Reject
    Publish --> Close["HTTP·SSE 종료 / DB engine·생산자 정리"]
    Cleanup --> Close
    Reject --> Close
```

근거: [conversation_records.py](apps/api/src/law_rag_api/conversation_records.py), [question_recording.py](apps/api/src/law_rag_api/question_recording.py), [question_routes.py](apps/api/src/law_rag_api/question_routes.py), [question_stream.py](apps/api/src/law_rag_api/question_stream.py), [실제 DB·저장 실패·연결 종료 검사](apps/api/tests/test_question_recording.py). 진행 중 모델 호출 동안 DB 트랜잭션을 유지하지 않으며, 기존 법률 검증을 통과한 최종 이벤트만 완료 기록이 된다. 타임아웃은 고정 실패로 기록한다. 프로세스 강제 종료·DB 장애 후 복구는 후속 RAG-149이며, 외부 제공자의 연산 취소나 정확히 한 번 과금은 보장하지 않는다. 중복 제출 제어는 RAG-112에서 연결한다.

## Project 2 — 제출 멱등 키와 저장 결과 재생 (RAG-112)

대화에 기록하는 질문에는 UUID `Idempotency-Key`가 필수다. 대화 없는 기존 요청은 이 헤더를 받지 않는다. 키를 재사용해도 원문·모델 실행은 추가하지 않는다. 재생은 과거 저장 결과이며 최신 자료 재조회가 아니다. 서버의 서울 기준일이 바뀌면 같은 키를 새 질문으로 재사용하지 않고 충돌 처리한다. 기록·소유권의 자동 만료는 추가하지 않는다.

```mermaid
flowchart TD
    Request["JSON/SSE 질문 / conversation_id·Idempotency-Key"] --> Validate["UUID 헤더 조합·Origin·JSON / Bearer 소유권"]
    Validate --> Lock["최대5초 tx / 대화 FOR UPDATE"]
    Lock --> Identity["원문 DTO·서울 기준일·계약 버전 SHA-256 / 같은 대화·키 조회"]
    Identity -->|없음| Insert["원문·running·불변 key/fingerprint 원자적 INSERT / DB 대화+키 UNIQUE"]
    Insert --> Commit["commit 후 한 요청만 기존 모델 실행 / DB tx 종료"]
    Identity -->|다른 내용·기준일| Conflict["409 state_conflict / 기존 실행 불변 / 모델 호출 없음"]
    Identity -->|같은 입력·running| Running["409 request_in_progress / 기존 request_id / 자동 재시도 금지"]
    Identity -->|같은 입력·최종 상태| Replay["저장 terminal 타입·request_id·state 검사 / 모델 호출 없음"]
    Replay --> JSON["JSON은 원래 최종 이벤트·상태코드 재생"]
    Replay --> SSE["SSE는 저장 최종 이벤트 1개 / 전송 sequence만1 / answer·request_id 불변"]
    Commit --> Durable["RAG-111 최종 저장·실패·취소 처리 / 실패·취소도 같은 키로 재실행 안 함"]
    JSON --> Header["서버가 조회한 원래 request_id를 body·SSE ID·응답 헤더에 일치 / no-store"]
    SSE --> Header
    Running --> Header
    Lock -->|타 소유자·미존재| Reject["401/404 / 실행 존재·결과 노출 없음"]
    Durable --> Close["DB·생산자 정리 / RAG-149 강제 종료 복구는 후속"]
    Header --> Close
    Conflict --> Close
    Reject --> Close
```

근거: [멱등 계약](apps/api/src/law_rag_api/question_idempotency.py), [호출 경계](apps/api/src/law_rag_api/question_recording.py), [0013 키 제약](apps/api/migrations/versions/0013_question_idempotency.py), [최초 동시 제출·진행 중 재전송·교차 전송 재생 검사](apps/api/tests/test_question_idempotency.py). 인증 후 같은 대화 잠금을 잡고 기존 실행 조회와 신규 입력 생성을 직렬화한다. 모델 실행 중에는 잠금을 유지하지 않는다. 기존 migration 이전 기록은 키 쌍이 null이며 새 키로 재실행한 것으로 위장하지 않는다. 프로세스 강제 종료 후 running 기록은 자동 모델 재시도로 우회하지 않는다. DB 마이그레이션은 명시적 적용이며 공유·운영 환경에 자동 적용하지 않는다.

## Project 2 — 출처를 보존하는 현재 질문 문맥 선택 (RAG-121)

선택기는 원문을 확인된 사실로 승격하지 않는다. 최신 확인 사실의 원문 위치·확인 메시지·버전을 검증하고 같은 대화·현재 입력 순번까지의 자료만 사용한다. 최근 발언은 사용자 질문 전체를 최대4개 선택해 별도의 미확인 발언으로 표시한다. assistant 초안·과거 법률 주장은 문맥 발언으로 넣지 않는다.

```mermaid
flowchart TD
    Caller["신뢰된 내부 호출자 / Bearer 소유권·대화 잠금 / 현재 원문 ID"] --> Current["같은 대화의 실재 user QuestionRequest / 현재 순번 고정"]
    Current --> Boundary["DB에서 명시적 다른 사건/별도 설비 문구·구조화 목적 전환의 마지막 순번 / 전체 원문 전송 없음"]
    Current --> Recent["현재보다 앞선 user 질문 최대5행 조회 / 최대4개 온전한 질문 선택"]
    Current --> Latest["RAG-117 최신 버전 우선 / 확인만·충돌 키·100개 상한"]
    Latest --> Proof["최대200개 출처/확인 메시지 ID 조회 / 같은 대화·role·원문 quote·순번 검사"]
    Proof -->|미존재·다른 대화·현재 이후 확인| Reject["고정 context 오류 / 오래된 사실로 대체하지 않음"]
    Proof --> Scope["지원하는 태양광 사실 키 / 주제 시작 뒤 확인 / 현재 명시 입력과 대조"]
    Scope -->|이전 주제·관련 없는 키| Exclude["excluded_fact_keys / 과거 값 유지·프롬프트 사실에서 제외"]
    Scope -->|서로 충돌·현재 명시 값 불일치| Ask["requires_confirmation / 해당 키 제외 / 확인 필요"]
    Scope -->|유효| Facts["memory UUID·version·source span·확인 메시지 ID 유지 / 확인 사실 목록"]
    Latest -->|상한 초과| Limit["source_limit / 일부만 완전한 사실로 제공하지 않음"]
    Recent --> User["현재 주제·과거 순번 / user_utterance_not_confirmed_fact / 제외 이력 존재 표시"]
    Facts --> Result["context_not_legal_evidence / ready는 구조적으로 선택 가능하다는 뜻"]
    User --> Result
    Ask --> Result
    Exclude --> Result
    Limit --> Result
    Result --> Close["짧은 읽기 tx·연결 종료 / 모델·사용자 대기 없음"]
    Result -.-> Later["아직 미연결: RAG-122 문맥 크기 예산 / RAG-123 검색·생성 연결 / RAG-124 의미 품질 평가"]
```

근거: [context_selection.py](apps/api/src/law_rag_api/context_selection.py), [context_loading.py](apps/api/src/law_rag_api/context_loading.py), [고정6사례37턴·순번·추론 경계 검사](apps/api/tests/test_context_selection.py), [실제DB·정정·철회·오래된 주제 전환 검사](apps/api/tests/test_context_loading.py). 명시적 주제 전환 규칙은 보수적 휴리스틱으로 자유문장 의미 분류 전체를 보장하지 않는다. 선택한 사실도 공식 법률 근거가 아니며 원문 발언은 현재 확인 사실을 덮어쓰지 않는다. 정정·철회는 최신 버전 선택으로 반영하며 현재 입력 뒤의 확인이 섞이면 실패한다. 원문 텍스트는 자르지 않고 메시지 단위로 선택한다. 읽기 도중 변경을 막기 위한 대화 잠금은 호출자가 같은 트랜잭션에서 보장한다.

## Project 2 — 문맥 크기·누락·추가 조회 경계 (RAG-122)

모델에 전달할 `ContextPacket`의 정확한 JSON UTF-8 크기를 기본32KiB로 제한한다. 측정 단위는 바이트와 현재 질문의 Unicode 코드포인트이며, 토큰 수·과금액으로 간주하지 않는다. 현재 질문은 전체를 우선 배치하고 확인 사실, 최근 발언 순으로 온전한 항목만 넣는다. 원문 DB 전송은 먼저 JSONB 텍스트의 UTF-8 바이트 합계를 검사해 조회당 최대512KiB로 제한한다. 기본 조회와 단일 추가 조회를 합한 상한은1MiB다.

```mermaid
flowchart TD
    Read["소유권·대화 잠금 아래 현재/최근/확인 출처 ID 선택"] --> Sum["DB octet_length 합계 / 원문 전체 전송 전512KiB 검사"]
    Sum -->|초과| Unknown["source_limit / inventory_complete=false / 사실부재로 표시하지 않음 / 원문 유지"]
    Sum -->|이하| Select["RAG-121 원문·확인·주제 경계 검증"]
    Select --> Packet["현재 QuestionRequest 전체 / JSON UTF-8 실제 직렬화 크기"]
    Packet -->|현재 입력만으로 초과| AskInput["requires_confirmation / 입력 조용히 자르지 않음 / 모델 packet=null"]
    Packet --> Facts["목적·사건일·지역·용량·설치장소·단계·소유·계약 순 / 사실 전체 배치"]
    Facts -->|사실 항목 하나라도 초과| AskFact["fact_budget_exceeded / memory UUID·version·제외 사유 / 일부만 완전한 packet으로 공개 금지"]
    Facts --> History["최근 발언 전체 / 최신 우선 / 예산 제외는 메시지 ID·사유 기록"]
    History --> Older{"처음/앞서 질문 참조·이력 누락"}
    Older -->|예| Page["additional_history_required / before 순번 / 최대4개·단일 추가 조회·512KiB 사전 검사"]
    Page -->|원문 충분| History
    Page -->|여전히 이전 페이지 존재·원문상한| Ask["추가 확인 또는 source_limit / 무한 조회·모델 재실행 없음"]
    History -->|생략 질문에 필요한 발언이 안 들어감| Ask
    Older -->|아니요·필수 항목 적합| Ready["ready /32KiB 이하 실제 packet / 사실 누락·이전 주제 제외·바이트 제외 별도"]
    Unknown --> Stop["모델 호출 가능한 packet 없음 / 기존 입력·기록 보존"]
    AskInput --> Stop
    AskFact --> Stop
    Ask --> Stop
    Ready -.-> Connect["미연결: RAG-123 검색/생성 연결·실제 모델 사용량 측정 / RAG-124 의미 품질 검증"]
```

근거: [context_budget.py](apps/api/src/law_rag_api/context_budget.py), [원문 사전 상한·추가 페이지](apps/api/src/law_rag_api/context_loading.py), [바이트 경계·불완전 packet 차단 검사](apps/api/tests/test_context_budget.py), [실제 DB 추가 조회·상한 검사](apps/api/tests/test_context_loading.py). 사실 예산 초과나 필수 선행 발언 누락이면 확인 후 재질문해야 한다. `not_confirmed_fact_keys`는 현재 확인값이 없다는 뜻이며 0·false·해당 없음으로 대체하지 않는다. 제외된 이전 주제 키와 바이트 때문에 제외한 항목은 따로 보존한다. 추가 조회는 주제 시작과 현재 입력 순번 안에서만 가능하며 원문·토큰·비밀값을 로그에 남기지 않는다. 이 단계는 모델을 호출하지 않으므로 실제 토큰·비용 측정 성공을 주장하지 않는다.

## Project 2 — 선택 사실의 검색·생성·추가 질문 연결 (RAG-123)

대화에 기록한 live 질문만 서버가 현재 실행의 원문 ID로 문맥을 준비한다. 사용자가 보낸 원문 DTO는 그대로 저장하고, 확인된 목적·지역·사건 날짜만 별도의 유효 검색 DTO에 채운다. 용량 등은 단위·출처·버전을 유지한 비법률 문맥으로 전달한다. 선택·추가 조회·검색 질의 크기가 불충분하면 고정 추가 질문으로 종료하며 모델을 호출하지 않는다.

```mermaid
flowchart TD
    Recorded["RAG-111/112 / 원문·running 선저장 / 같은 키 재생은 문맥 재실행 없음"] --> Prepare["최대5초 인증·대화 잠금 / 현재 실행 user_message_id로 선택121·예산122 / 필요 시 추가페이지1회"]
    Prepare -->|부족·충돌·긴 검색질의·날짜 미확인| Clarify["accepted + 코드가 만든 needs_clarification / 원문·입력 유지 / 모델0회"]
    Prepare --> Compile["원문 question 불변 / 현재 명시 필드 우선 / 확인된 purpose·region·event_date 타입 검증"]
    Compile --> Snapshot["선택 원문 ID·기억 버전·주제 범위 SHA-256 / 읽기 tx 종료"]
    Snapshot --> Execute["기존 실행290초·모델최대2회·공유 계정 예산 / 모델 중 DB tx 없음"]
    Execute --> Search["검색만 같은주제 user 발언+확인값으로 보완 / 최대4000 codepoints / 공식 자료 검색·EvidencePack 재사용"]
    Search --> Generate["기존 NVIDIA 단일요청 / 원래 질문·확인 사실·미확인 발언 역할 분리 / 문맥32KiB·전체 prompt 기존상한 검사"]
    Generate --> Gate["기존 원문 인용 검증·답변 공개 게이트 / 기억 ID는 evidence_id 아님 / 확인된 사실의 중복 질문 제외"]
    Gate --> Guard["최대5초 재인증·선택 snapshot 재검사 / 최종 이벤트는 아직 비공개"]
    Guard -->|변경| Changed["이전 조건의 답변 대신 고정 재확인 / 추가 모델 호출 없음"]
    Guard -->|검사 실패| Failed["timeout/upstream_unavailable / 정상 답변으로 바꾸지 않음"]
    Guard -->|유효| Finalize["최대5초 tx / 대화 FOR UPDATE / 같은 트랜잭션에서 snapshot 재검사와 terminal 저장"]
    Changed --> Finalize
    Failed --> Finalize
    Clarify --> Finalize
    Finalize -->|검사와 저장 사이 정정 경쟁| Canonical["공개 전 최종 needs_clarification 확정 / 정정 쓰기는 같은 대화 잠금으로 직렬화"]
    Canonical --> Commit["assistant 최종 이벤트·run 상태 commit 확인 / JSON·SSE에 저장한 이벤트 하나만 전달"]
    Finalize -->|유효| Commit
    Finalize -->|저장 실패| Storage["완료 미공개 / 원문 유지 / 불확실한 running은149 복구 대상"]
    Execute -->|취소| Cancel["provider/생산자 cancel·await / bounded 취소 기록 / 닫힌 연결 출력 없음"]
    Commit --> Close["DB·HTTP·생산자 정리"]
    Storage --> Close
    Cancel --> Close
```

근거: [문맥 컴파일](apps/api/src/law_rag_api/question_context.py), [소유권·snapshot 검사](apps/api/src/law_rag_api/recorded_context.py), [저장과 공개 경계](apps/api/src/law_rag_api/question_recording.py), [기존 서비스 연결](apps/api/src/law_rag_api/question_service.py), [모델 요청](apps/api/src/law_rag_api/nvidia_generation.py), [추가 질문 게이트](apps/api/src/law_rag_api/answer_gate.py), [실제DB·모델 중 정정·검사/저장 경쟁 검사](apps/api/tests/test_recorded_context.py). 검색용 과거 발언은 검색 질의에만 들어가며 게이트의 현재 질문을 바꾸지 않는다. 모델에 전달한 기억·발언은 공식 근거 목록에 추가하지 않는다. 최종 저장 잠금 안에서 다시 검증해 사전 검사 직후 정정이 끼어드는 경쟁도 막는다. 실패·취소·재생의 기존 경계는 유지한다. 현재 입력 순번과 불변 원문·기억 이력으로 사실 출처를 추적하며 새 스키마·요약 서비스는 추가하지 않았다. 제공자 응답의 입력/출력 토큰은 기존 계측을 재사용하고 문맥 UTF-8 바이트와 구분한다. 합성 제공자+실제DB 구조 검증은 RAG-124의 실제 법률 의미 정확성 평가를 대체하지 않는다.

## Project 2 — 브라우저 대화 목록·다시 열기·입력 보존 (RAG-113)

API 주소가 설정된 앱은 소유권이 있는 대화 화면을 사용한다. 저장된 자격정보가 없으면 페이지 진입만으로 소유자·대화를 만들지 않는다. 사용자의 새 대화 시작으로 발급·저장을 진행한다. 대화의 자동 만료는 없고 브라우저 자격정보 소실 시 복구·다른 기기 이전은 지원하지 않는다.

```mermaid
flowchart TD
    App["App / API base URL"] --> Credential["버전1 localStorage credential 읽기 / API 환경별 namespace"]
    Credential -->|존재| Owner["GET anonymous-owners/current / Authorization만 / cache에는 owner UUID만"]
    Credential -->|없음| Wait["새 대화·목록 선택 안내 / 자동 발급·모델 호출 없음"]
    Wait --> New["새 대화 시작 / 동기 ref·mutation pending으로 중복 방지"]
    New --> Lock["브라우저 Web Lock / 저장 가능성 probe / 기존 credential 재확인"]
    Lock -->|아직 없음| Issue["POST anonymous-owners / 새 credential 응답 / 보관 실패 시 메모리 pending으로 재발급 방지"]
    Issue --> Persist["localStorage 저장·다시 읽어 확인 / cookie 없음"]
    Lock -->|기존 저장값| Owner
    Persist --> Owner
    Owner -->|사용자 새 대화 요청일 때만| Create["POST conversations / commit된 UUID / 원래 선택은 성공 전 유지"]
    Owner --> Queries["TanStack Query / owner UUID·API 주소로 분리 / 목록·선택 상세 병렬 GET"]
    Queries --> List["목록20개·opaque cursor / 더 보기 / GET 실패 재시도는 읽기만"]
    Queries --> Detail["원문·최종 기록50개·고정 through cursor / UUID·순번·terminal schema 검증 / draft progress 거부"]
    Create --> URL["conversation UUID URL pushState / 뒤로·앞으로 popstate / invalid URL 요청 안 함"]
    List --> URL
    URL --> Switch["이전 실행 abort·late result 무효화 / 선택 heading 초점 / 대화 key로 화면 분리"]
    Switch --> Draft["대화별 메모리 초안 + owner/conversation별 sessionStorage / 검증 실패 입력도 원문 유지"]
    Draft -->|저장 실패| DraftError["메모리 입력 보존 / 새로고침 전 복사 안내 / 기존 저장본 삭제 없음"]
    Draft --> Submit["원래 QuestionRequest 검증 / 내부 ID를 본문에 추가 안 함"]
    Submit --> Key["localStorage 제출 ledger / 원문 SHA-256·UUID key·pending/terminal / 불확실한 동안만 원래 요청 보관"]
    Key -->|동일 pending| Reuse["같은 key 재사용 / 다른 입력은 상태 확인 필요 / 자동 재전송 없음"]
    Key -->|명확한 최종 뒤 새 사용자 제출| Fresh["새 logical key / 저장 확인 후 단일 POST"]
    Reuse --> Stream["conversation_id query / Authorization·Idempotency-Key header / credentials omit·redirect error"]
    Fresh --> Stream
    Stream --> Response["진행 표시·취소 / 검증 terminal만 표시 / readonly 기록 invalidate"]
    Detail --> History["이전 user 원문·확인 action·completed/failed/cancelled / 현재 답변과 중복 제거"]
    Response --> History
    History --> Source["최신 AnswerView 인스턴스 유지 / 기록 GET 도착이 열린 출처 dialog를 닫지 않음"]
    Response --> Ack["실제 terminal 또는 같은 request ID의 저장된 최종 run으로 ledger 확인"]
    Credential -->|다른 탭에서 변경·삭제| Changed["관련 GET 취소·cache 분리 / credential 재검증 / 자동 회전·기존 데이터 삭제 없음"]
```

근거: [ConversationWorkspace](apps/web/src/components/ConversationWorkspace.tsx), [기록 표시](apps/web/src/components/ConversationHistory.tsx), [소유권 hook](apps/web/src/hooks/useAnonymousOwner.ts), [대화 API 검증](apps/web/src/api/conversations.ts), [브라우저 저장](apps/web/src/api/conversation-session.ts), [제출 ledger](apps/web/src/api/submission-ledger.ts), [SSE hook](apps/web/src/hooks/useQuestion.ts), [브라우저 검사](apps/web/tests/screen/conversations.spec.ts). 초안은 현재 탭의 입력 보존용이며 서버 기록의 보관·소유권과 별개다. 브라우저 저장이 실패해도 현재 창의 메모리 초안을 유지하며 내용을 조용히 자르지 않는다. 알 수 없는 전송 결과의 조회·새 시작 안내는 아래 RAG-114 흐름을 사용한다. 기존 무대화 질문 컴포넌트의 전송·출처 검사는 독립 fixture로 유지하고, 실제 앱의 소유권/대화 흐름은 별도로 검증한다. Playwright는 별도 포트를 지정할 수 있으며 다른 서버를 재사용하거나 종료하지 않는다.


## Project 2 — 대화 조회·제출 실패 복구 (RAG-114)

자동 만료는 없다. 401은 자격정보 확인 실패로 안내하고 자동 발급·교체·서버 폐기를 하지 않는다. 사용자가 경고를 확인해 새로 시작하면 현재 창의 미전송 입력을 새 대화로 복사한다. 저장 실패 시 메모리 입력을 유지하고 수동 보관 재시도를 제공한다. 목록·기록 GET이 실패해도 이미 읽은 자료와 선택 URL을 유지하며 오래된 표시임을 알린다.

```mermaid
flowchart TD
    Submit["사용자가 질문 제출"] --> Lock["API/owner/conversation별 Web Lock / 같은 pending 본문은 같은 key / 다른 본문 차단"]
    Lock --> Pending["localStorage pending: key·원문 hash·원래 QuestionRequest / 저장 검증 후 POST"]
    Pending --> SSE["단일 SSE 요청 / 자동 재접속·재전송 없음"]
    SSE -->|불확실·취소·연결 종료| Preserve["편집 중 입력·기존 결과 유지 / 이전 요청 상태 확인 버튼"]
    Preserve --> GET["사용자 수동 GET conversations/id/submissions/client_key / retry false / no polling"]
    GET --> Owner["bearer 소유권 확인 / 기존 runs unique key + 원래 user message 조회 / no-store"]
    Owner -->|타인·없음| Missing["404 / 원래 요청이 남아 있으면 명시적 동일 key 재전송 선택"]
    Owner -->|진행 중| Running["같은 request ID / terminal null / 다시 확인 안내 / 추가 모델 없음"]
    Owner -->|최종 저장| Verify["state·terminal request ID·원문 hash·현재 ledger key 대조"]
    Verify --> Restore["기존 terminal만 복원 / 입력은 덮어쓰지 않음 / 조회 완료 heading 초점"]
    Restore --> Ack["terminal ledger / 원래 요청 중복 사본 제거 / hash·key·run ID만 유지"]
    SSE -->|검증 terminal| Ack
    Missing -->|사용자 선택| SSE
    GET -->|503·검증 실패| Error["이전 기록·입력 보존 / 수동 GET 재시도 / 상태 성공으로 간주 안 함"]
    Auth["401·브라우저 저장 오류"] --> Warn["분실 복구·기기 이전 미지원 안내 / 자동 교체 없음"]
    Warn -->|사용자 경고 확인| Fresh["현재 입력 메모리 보존 / 로컬 자격정보 제거 / 명시적 발급·새 대화 / 새 namespace에 입력 복사"]
    Fresh -->|실패| Backup["현재 창 백업 입력 유지 / 내용 복사·재시도"]
```

GET 상태 조회는 기록 페이지의 50개 제한과 독립적이며 DB 쓰기·모델 실행을 하지 않는다. 원래 요청은 결과가 불확실한 동안만 ledger에 추가 보관한다. 여러 탭의 새 key 발급·진행 ACK·최종 ACK·조회 ACK를 같은 Web Lock으로 직렬화하고 과거 요청의 늦은 응답은 새 key에 반영하지 않는다. 이전 진행 중 응답이 이미 확인한 최종 상태를 되돌리지 않는다. 명시적 재전송은 같은 원문·key를 사용하므로 서버 RAG-112의 중복 실행 차단이 적용된다. 기본 기준일이 달라져 서버 입력 fingerprint가 달라진 요청은 충돌로 안내하며 새 요청으로 자동 우회하지 않는다. 외부 모델 과금의 exactly-once와 법률 답변 품질은 이 검사의 보장 범위가 아니다.

근거: [소유권 상태 조회](apps/api/src/law_rag_api/conversation_routes.py), [DB·HTTP 검사](apps/api/tests/test_submission_status.py), [복구 UI](apps/web/src/components/SubmissionRecovery.tsx), [제출 ledger](apps/web/src/api/submission-ledger.ts), [복구 hook](apps/web/src/hooks/useQuestion.ts), [실제 브라우저 실패 검사](apps/web/tests/screen/conversation-recovery.spec.ts). 280px·긴 한글·유효하지 않은 초안·입력 보관 재시도·선택 유지·수동 GET·동일 key 재전송·명시적 자격정보 새 시작·초점 복귀를 확인한다. 브라우저 오류 주입 검사는 모델/네트워크 응답 fixture이며 실제 API/DB 검증과 구분한다.


## Project 2 — 기억 목록·확인·정정·원래 발언 (RAG-118)

선택한 대화의 조건 목록은 사용자가 펼칠 때 소유권 GET으로 읽는다. 확인 사실·미확인 정보·모델 추정을 구분하고 법률 근거로 취급하지 않는다. 수정·확인·제외는 기존 MemoryChange API를 호출하며 모델을 실행하지 않는다.

```mermaid
flowchart TD
    Open["조건 목록 열기"] --> List["owner/conversation별 TanStack GET memories / 20개 cursor / retry false"]
    List --> Card["종류·확인 상태·현재 값 / 정정 입력 / 목록 접어도 편집 상태 유지"]
    Card --> Source["원래 발언 보기 / GET memories/id/source?version=n"]
    Source --> Own["bearer 소유권 / 같은 대화·기억·정확한 버전 / 원본 메시지·경로·code point span 재검증"]
    Own --> Text["검증한 원문 text·source 반환 / no-store / 쓰기·모델 없음"]
    Text --> View["클라이언트 ID·버전·source·Unicode span 검증 / 원문 heading 초점 / 닫기 원버튼 초점"]
    Card --> Submit["동일 행 mutation pending 중 중복 방지 / expected_version + confirm/correct/retract"]
    Submit --> Tx["기존 API conversation FOR UPDATE / 버전 대조 / 증명 메시지와 새 버전 원자적 저장"]
    Tx -->|성공| Known["서버가 확인한 최신 값·확인/제외 상태 즉시 반영 / 후속 목록 GET 실패에도 유지"]
    Known --> Refresh["조건·대화 기록 GET invalidate / 제외된 행 제거 시 목록 heading 초점"]
    Tx -->|409 또는 실패| Keep["정정 입력 보존 / 자동 재저장 없음 / 조건 GET 새로 확인"]
    Keep -->|최신 버전 변경| Review["저장 비활성 / 최신 내용 명시적 검토 / 입력은 그대로"]
    Review --> Submit
    List -->|실패·기존 data 있음| Cached["이전에 읽은 조건임을 표시 / 입력·기존 기록 유지 / 수동 GET 재시도"]
```

원문 조회는 최신 버전으로 자동 대체하지 않으며 과거 버전의 최초 발언도 다시 확인할 수 있다. 정정 후 새 버전은 기존 서버 규칙대로 사용자의 정정 증명 메시지를 출처로 삼는다. 원문은 text로 렌더링하고 외부 문서 지시를 실행하지 않는다. 설치 목적은 기존 enum 값을 한국어 선택지로 편집한다. 실패·버전 충돌·목록 접기에도 편집 입력을 자르거나 지우지 않는다. 서로 다른 창의 동시 정정은 기존 expected_version 검증으로 하나만 허용하며 원격 네트워크 과금 exactly-once를 주장하지 않는다.

근거: [기억 API](apps/api/src/law_rag_api/memory_routes.py), [원문 검증](apps/api/src/law_rag_api/memory_contracts.py), [화면](apps/web/src/components/MemoryPanel.tsx), [Zod API](apps/web/src/api/memories.ts), [원문 소유권·버전 검사](apps/api/tests/test_memory_source.py), [브라우저 검사](apps/web/tests/screen/memories.spec.ts). 실제 280px 브라우저에서 정정409·조회/저장503·긴 한글·키보드 열기/닫기·검토 후 저장·제외 후 초점 복귀를 검사하며, 응답 fixture 기반 UI 검사는 실제 API/DB 검사와 구분한다.

[RAG-119 후속 답변 회귀 검사](apps/api/tests/test_memory_followup_regression.py)는 실제 DB·소유권 HTTP·문맥 선택·기존 검색·인용/gate를 유지하고 모델 어댑터만 합성 응답으로 고정한다. 지역·목적·용량·날짜 각각의 정정 전후를 JSON/SSE 양쪽에서 검사하며, 최신 기억 ID/버전/증명 메시지·정정 인용과 검색용 typed 입력이 일치해야 한다. 목적 선택은 기존 계약의 `self_consumption`/`generation_business`를 사용한다. 철회 뒤 과거 값 재등장·다른 대화의 사실 혼입·미확인 발언/모델 추정의 확인 사실 승격을 실패로 판정한다. 원래 발언·과거 버전은 역사 기록으로 보존하며 이를 현재 확인 사실로 다시 선택하지 않는다. 연속 질문은 기존 admission 간격을 준수하고 공유 ProviderBudget을 변경하지 않는다. 고정 합성 모델 출력의 구조 검증이며 실제 법률 의미·한국어 모델 품질 수용은 RAG-124와 Project 1의 선행 결과를 기다린다.

## Project 2 — PostgreSQL saver·Transaction Pooler 호환성 (RAG-144)

검증한 조합은 LangGraph **1.2.24**, checkpoint **4.3.2**, checkpoint-postgres **3.2.1**, psycopg **3.3.9**, psycopg-pool **3.3.3**이다. 앞의 세 버전은 직접 고정하며 lock에는 saver 1개만 추가했다. 기존 PostgreSQL과 같은 DB를 정본으로 사용하는 요구에 필요한 라이브러리이며 추가 유료 서비스는 없다. 현재 질문 그래프에는 아직 연결하지 않는다. 실제 영속 저장 연결과 명시적 migration은 후속 RAG-145가 담당한다.

```mermaid
flowchart TD
    Probe["호환성 검사 / 격리 law_rag_checkpoint_test / JSON DTO·합성 Interrupt"] --> Open["open_checkpoint_saver / autocommit·dict_row / prepare_threshold None / connect timeout 5s"]
    Open --> Saver["고정 AsyncPostgresSaver 하위 adapter / runtime setup 즉시 거부"]
    Saver --> Cursor["upstream cursor lock / 명시적 pipeline 경로 미사용 / 짧은 transaction"]
    Cursor --> Local["SET LOCAL search_path pg_catalog,chat_checkpoint / statement 5s·lock 2s·idle 5s"]
    Local --> Pool["실제 TLS PgBouncer 1.25.1 / transaction mode / backend 2개 / prepared statement 지원 끔"]
    Pool --> DB["비공개 checkpoint tables / PUBLIC schema·table 권한 없음"]
    DB --> Commit["각 saver 작업 commit 또는 rollback / idle 상태 / 모델·사용자 대기 transaction 없음"]
    Commit --> Interrupt["graph interrupt 저장 / 연결 close / 새 saver·새 graph로 read·resume"]
    Saver --> Decode["pickle fallback False / 명시적 msgpack·JSON 추가 allowlist 빈 목록 / framework 내장 안전 타입만"]
    Decode -->|임의 callable·앱 클래스| Block["임의 Python 함수 실행·클래스 복원 차단 / 바이트·dict DTO는 후속 경계에서 검증"]
    Open -->|종료·취소·예외| Close["소유한 connection만 shield / 5s 이내 close / 미종료 transaction rollback"]
    DDL["후속145 / Alembic 명시적 DDL 소유"] -.-> DB
```

`from_conn_string()`의 기본 `prepare_threshold=0`과 세션 `search_path`를 사용하지 않는다. 이 adapter는 고정 버전의 `_cursor`에만 의존하므로 버전 변경 시 같은 검사를 다시 수행한다. writer가 요청하는 명시적 upstream pipeline 대신 하나의 짧은 트랜잭션에서 로컬 설정을 적용한다. psycopg의 내부 batch 실행을 포함한 실제 저장·중단·복원을 transaction pool에서 검사한다. PgBouncer의 서로 다른 두 backend를 강제로 점유·해제하여 **동일 saver client가 backend B→A로 이동해도 저장 테이블 조회·원문 상태 복원이 유지되고 prepared statement가 0개**임을 확인한다. 서버 커넥션의 세션 설정을 정본으로 삼지 않는다.

직렬화는 `JsonPlusSerializer(pickle_fallback=False, allowed_json_modules=[], allowed_msgpack_modules=[])`를 사용한다. 라이브러리 내장 안전 타입의 `Interrupt`는 복원되지만 임의 `os.system` 실행과 앱 `QuestionRequest` 클래스 생성은 차단한다. upstream은 금지 타입 일부를 dict/값으로 반환하므로, 이것만으로 애플리케이션 상태의 의미·권한을 검증했다고 주장하지 않는다. 후속 저장 경계는 명시적인 JSON DTO·run/conversation ID·버전을 검증하며 DB 소유권이 없는 외부 입력을 serializer에 직접 넘기지 않는다. 현재 RAG 내부 Pydantic/SDK 객체를 그대로 영속화하는 설계는 채택하지 않는다.

DDL/setup은 요청·앱 시작·재개에서 실행하지 않는다. 호환성 검사의 upstream `setup()`은 이름과 호스트를 검사한 전용 로컬 DB의 **직접 연결**에서만 실행한다. 해당 setup의 concurrent index와 migration ledger 구조를 확인했고, 후속145 Alembic은 버전별 DDL을 명시적으로 소유한다. 공유 DB에 스키마를 적용하지 않았다. 로컬 PgBouncer가 재현한 transaction-pooling 계약의 검증이며 실제 원격 Supabase Pooler의 버전·권한·네트워크까지 검증한 것으로 표시하지 않는다.

근거: [adapter](apps/api/src/law_rag_api/checkpoint_storage.py), [실제 Pooler·직렬화·취소·브라우저 권한 검사](apps/api/tests/test_checkpoint_storage.py), [공식 AsyncPostgresSaver](https://reference.langchain.com/python/langgraph.checkpoint.postgres/aio/AsyncPostgresSaver), [Psycopg prepared statements](https://www.psycopg.org/psycopg3/docs/advanced/prepare.html), [PgBouncer transaction pooling 계약](https://www.pgbouncer.org/features.html). 옵트인 통합 검사는 `CHECKPOINT_TEST_DATABASE_URL`과 `CHECKPOINT_TEST_DIRECT_URL` 모두 localhost의 `law_rag_checkpoint_test`인지 확인한다. 기본 테스트가 환경 없이 skip한 것을 실제 Pooler 검증 성공으로 세지 않는다.

후속145의 연결 수명 결정: 위 `open_checkpoint_saver`는 **DB I/O 한 번의 범위에서만** 사용한다. 실제 그래프 전체·모델 호출·도구 실행·사용자 대기를 이 context로 감싸지 않는다. 후속 경계는 saver 객체/검증한 상태 ID만 유지하고 각 저장·조회에 단기 connection을 열어 종료해야 한다. 호환성 graph probe는 외부 모델·도구를 호출하지 않는 독립 검사다.

## Project 2 — 소유권이 있는 체크포인트·단기 연결 (RAG-145)

명시적 migration `0014`는 비공개 `chat_checkpoint`에 threads와 고정 saver 테이블4개를 생성한다. 기존 `chat.runs`의 `(request_id,conversation_id)` unique 제약과 threads의 composite FK로 실행·대화를 결합하고 `thread_id='run:' + execution UUID`를 강제한다. checkpoint/blob/write는 이 threads에 FK로 연결되어 명시적 익명 소유자 폐기 시 원문·실행과 함께 cascade 삭제된다. 다섯 테이블 RLS를 활성화하고 PUBLIC·anon·authenticated의 schema/table 접근을 회수한다. app 시작·request·배포에서 library setup/자동 migration을 호출하지 않는다.

```mermaid
flowchart TD
    Run["기존 실제 chat.runs 실행 UUID + conversation UUID + bearer"] --> Bind["bind_checkpoint_run / 기존 소유권 helper / running run 대조 / 서버가 thread_id 계산"]
    Bind --> Thread["chat_checkpoint.threads / composite FK / client 지정 thread ID 없음"]
    Graph["후속 그래프 실행 / sync durability / state JSON DTO"] --> Facade["OwnedCheckpointSaver / DB connection 없는 객체 / 실행별 I/O lock"]
    Facade --> Scope["config thread·namespace 대조 / state contract·실행·대화·버전·상태·32KiB 검증"]
    Scope --> Open["각 I/O만 단기 TLS connection / connect 5s / 전체 I/O 15s"]
    Open --> Auth["같은 짧은 transaction / threads→runs→conversation→owner digest / FOR KEY SHARE"]
    Thread --> Auth
    Auth -->|없음·타인| Deny["404 / checkpoint 접근·저장 안 함"]
    Auth --> Store["고정 TransactionCheckpointSaver / 로컬 search_path·시간 제한 / private tables"]
    Store --> Commit["commit·rollback / 소유 connection shield close ≤5s"]
    Commit --> Validate["조회한 channels·pending writes JSON/식별자 재검증"]
    Validate --> Return["DTO·checkpoint 반환 / history ≤50은 connection 닫은 뒤 yield"]
    Return --> Node["모델·도구·사용자 대기는 DB connection 없이 수행"]
    Node --> Facade
    Drop["소유자의 명시적 discard"] --> Cascade["chat 원문·run → thread → checkpoint/blob/write 삭제 / 기존 saver도 다음 접근 404"]
```

`AgentCheckpointState`는 `agent-checkpoint-v1`, execution/conversation UUID, 양의 strict state version, 제한된 상태 enum과 JSON data만 받는다. 상태 계약 검증 전에 plain JSON을 확인하여 이미 생성된 Pydantic 인스턴스의 재검증 생략도 허용하지 않는다. SDK/Pydantic 객체·잘못된 상태·다른 대화 식별자·과도한 JSON은 저장/복원 경계에서 거부한다. 새 상태 계약은 수용/확인 내용을 자동 승인하지 않으며, 사용자 결정의 계약·기대 버전·내용 hash 검증과 원자적 실행권은 각각 후속146·148에 남아 있다. 공개 질문 API나 사람 확인 루프는 아직 이 저장 경계에 자동 연결하지 않았으며 후속140/147이 실제 흐름을 연결한다.

저장 facade는 매 `aget_tuple`/`aput`/`aput_writes`/bounded `alist`마다 connection을 열고 닫는다. 소유권 조회와 해당 saver I/O는 같은 transaction에서 실행해 폐기와의 경합을 제한한다. DB URL은 기존 TLS 강제 정규화를 재사용하고 비밀값을 config·checkpoint·로그에 넣지 않는다. 역사 조회 소비자나 모델을 기다리며 DB cursor를 yield하지 않는다. 실제 그래프 통합은 `durability="sync"`로 앞선 저장이 끝난 뒤 노드에 진입하도록 한다. 검사에서 노드 진입·interrupt 반환 때 열린 owned connection 0개, 이미 사용한 connection 모두 closed임을 대조한다.

근거: [명시적 migration](apps/api/migrations/versions/0014_agent_checkpoints.py), [소유권 저장 경계](apps/api/src/law_rag_api/owned_checkpoints.py), [단기 connection](apps/api/src/law_rag_api/checkpoint_storage.py), [새 프로세스·변조·격리·폐기 검사](apps/api/tests/test_owned_checkpoints.py), [migration 왕복·최소 권한 검사](apps/api/tests/test_agent_checkpoint_schema.py). 직접 전용DB 관련35건과 실제 TLS transaction pool 경유6건을 구분해 확인한다. 실제 별도 Python 프로세스가 DB의 interrupt를 읽어 새 그래프로 재개한다. 격리 DB에서만 migration을 적용했고 공유/원격DB에는 적용하지 않았다. DB 상태의 구조·복원 검증이며 실제 법률 의미나 모델 품질 수용을 대신하지 않는다.

## Project 2 — 재개 후보의 소유권·버전·내용 검증 (RAG-146)

`prepare_resume`는 읽기 전용의 내부 검증 경계다. 실행권 획득·그래프 재개·기억 변경·모델 호출을 수행하지 않으며 클라이언트에 전달할 권한 토큰도 아니다. 실제147/148은 실행권을 얻을 때 다시 검증해야 한다. 공개 입력에 임의 thread/namespace를 받지 않고 서버가 execution UUID로 계산한 소유권 saver만 사용한다.

```mermaid
flowchart TD
    Response["새 요청의 bearer·대화/실행 UUID·ConfirmationResponse"] --> Latest["OwnedCheckpointSaver 최신 checkpoint 조회 / 각 I/O 뒤 connection close"]
    Latest --> State["waiting / AgentCheckpointState 실행·대화·상태 버전 / ConfirmationRequest 계약 대조"]
    State --> Display["저장된 pending interrupt 1개 / confirmation_view 전체 내용과 일치"]
    Display --> Owner["현재 owner/대화 및 chat.run running 재검사"]
    Owner --> Facts["동일 대화 memory ID별 최신 버전 / 철회·정정·누락·타대화 감지"]
    Facts --> Sources["기존 resolve_published_sources 재사용 / manifest·원문 hash·기준일·관측 경계 / 모델 호출 없음"]
    Sources --> Resolve["resolve_confirmation / owner·확인 UUID·expected version·binding hash·명시 만료·허용결정 검증"]
    Resolve --> Last["최신 checkpoint ID 다시 대조 / 검증 도중 교체 시 충돌"]
    Last -->|확인| Candidate["조사 계속 후보 / 아직 실행권·외부 변경 권한 없음"]
    Last -->|수정| Edit["재검증 필요 / next_action 없음"]
    Last -->|거절| Reject["next_action 없음 / 모델·조사 실행 없음"]
    State -->|잘못된 상태| Conflict["409 / 기존 기록 보존"]
    Display -->|불일치| Conflict
    Facts -->|바뀜| Conflict
    Sources -->|바뀜·확인 불가| Conflict
    Latest -->|소유권 없음| Deny["404 / 다른 실행 정보 노출 안 함"]
```

최신 사실/출처를 기다리던 snapshot 자체와 자기 비교해 승인하지 않는다. 기억은 실제 최신 버전을 읽고, 출처는 기존 검색·인용과 같은 manifest/date 선택 경계를 재사용하여 version/snapshot/raw hash가 유지되는지 확인한다. 요청 기준일은 명시된 snapshot 기준일을 보존한다. 자동 TTL은 없으며 명시된 `expires_at`만 검사한다. 과거 확인 내용이 바뀌면 새 확인이 필요하고 이전 hash로 우회하지 못한다. 수정·거절을 조사 재개 승인으로 바꾸지 않는다. 이 조회 검증과 실제 실행권 사이의 원자성·동시 재개·최종 결과 재사용은 RAG-148의 별도 책임이다.

근거: [재개 검증](apps/api/src/law_rag_api/resume_validation.py), [기존 확인 계약](apps/api/src/law_rag_api/confirmation_contracts.py), [실제 DB·Pooler 검사](apps/api/tests/test_resume_validation.py). 확인/거절/수정 반복 조회가 checkpoint를 쓰거나 모델을 재호출하지 않는지, 다른 사용자·잘못된 실행/확인 ID·오래된 버전·내용 hash·표시 내용 변조·종료 상태·명시 만료·실제 사실 정정/철회·타대화 사실·공식 출처 manifest 제거를 검사한다. 구조·권한·버전 검증이며 법률 의미 평가 통과를 주장하지 않는다.
