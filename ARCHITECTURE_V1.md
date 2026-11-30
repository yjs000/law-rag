# V1 아키텍처 — 직접 구현한 RAG

기준 코드: `abfc8b663cfb482db4c8d3a0be50c033a8b11f7a` · 작성일: 2026-11-30 (KST)

현재 저장소 코드의 구성과 실행 분기를 직접 조사한 문서다. Mermaid 지원 Markdown 뷰어에서 각 그림을 볼 수 있다.
V1은 `/v1/questions`와 직접 구현한 `PostgresLegalRepository` 검색·답변 경로를 뜻한다.
현재 웹의 `askQuestion()` 진입점은 V2를 호출한다. 아래 V1 질문 흐름은 V1 API를 호출하는 클라이언트 기준이다.
V2 전체 흐름은 [ARCHITECTURE_V2.md](ARCHITECTURE_V2.md)에 있다.

## 1. 전체 구성과 의존성

```mermaid
flowchart TB
    CLIENT["V1 API 클라이언트"]
    WEB["Next.js 공통 화면<br/>Google 로그인·대화 이력·근거·내보내기"]
    HTTP["FastAPI delivery<br/>Pydantic 입력 검증·CORS·오류 middleware"]
    Q["V1 answer_question<br/>단일 요청 예산·route·검색·생성·검증"]
    SEARCH["V1 검색 application<br/>retrieve_question_evidence"]
    REPO["PostgresLegalRepository<br/>직접 SQL·시간 필터·검색 trace"]
    ROUTER["NvidiaNimQuestionRouter<br/>typed route"]
    EMB["NvidiaNimEmbedder<br/>query 벡터·profile"]
    ANSWER["NvidiaNimAnswerer<br/>prompt·guided JSON·schema·재시도"]
    NIM["NVIDIA hosted NIM<br/>생성 모델·임베딩 모델"]
    DB[("PostgreSQL / Supabase<br/>공식 문서·버전·조문<br/>pgvector·PGroonga·runtime_flags")]
    IDENTITY["SupabaseAuth + PostgresIdentityRepository"]
    AUTH["Supabase Auth / Google OAuth"]
    HISTORY[("user_profiles·user_consents<br/>conversations·question_history<br/>checklist_exports·account_usage")]
    COLLECT["수동 collector / corpus publisher<br/>등록된 출구 IP에서 실행"]
    LAW["국가법령정보 공동활용 Open API"]
    RAW[("private 원문 Storage")]
    LOCAL["로컬 corpus bundle·벡터 cache"]
    CORE["law-rag-core<br/>도메인 타입·파서·출처·버전·persistence 계약"]

    CLIENT --> HTTP
    WEB -->|계정·대화·원문 API| HTTP
    HTTP --> Q
    HTTP -->|검색·조문·상태| REPO
    Q --> ROUTER --> NIM
    Q --> EMB --> NIM
    Q --> SEARCH --> REPO --> DB
    Q --> ANSWER --> NIM
    HTTP --> IDENTITY --> AUTH
    IDENTITY --> HISTORY
    Q -->|인증된 최종 응답 저장| IDENTITY
    COLLECT --> LAW
    COLLECT --> LOCAL
    COLLECT --> RAW
    COLLECT --> DB
    Q -.->|타입·순수 규칙 사용| CORE
    REPO -.-> CORE
    COLLECT -.-> CORE
```

생성 SDK는 NVIDIA의 OpenAI 호환 endpoint에 연결한다. `openai_answerer.py`는 공유 schema·prompt·검증 함수 모듈이고,
실제 생성 호출은 `nvidia_nim_answerer.py`가 담당한다. 도메인·application은 port와 주입된 callback을 사용한다.

근거: [composition](apps/api/app/bootstrap.py), [HTTP 조립](apps/api/app/main.py),
[V1 application](apps/api/app/application/v1/answering.py), [repository](apps/api/app/adapters/postgres_repository.py).

## 2. 공식 원문 수집 → 파싱 → V1 벡터 게시

```mermaid
flowchart TD
    START["Sync-Corpus.ps1 수동 실행"] --> PREP["prepare-current<br/>정확 명칭 허용 목록·현재 corpus snapshot 읽기"]
    PREP --> FETCH["법령 eflaw / 행정규칙 admrul<br/>JSON 목록·본문·삭제 목록 조회"]
    FETCH --> HTTP{"응답 결과"}
    HTTP -->|timeout·transport·5xx| RETRY["같은 포맷으로 최대 3회<br/>0.2초 × 2의 지수 backoff"]
    RETRY -->|재시도| FETCH
    RETRY -->|소진| FAIL["실패 종료<br/>게시·gate 변경 전이면 기존 corpus 유지"]
    HTTP -->|기타 HTTP 오류·Open API 오류| FAIL
    HTTP -->|200| JSON{"JSON 도메인 정규화 성공?"}
    JSON -->|예| RECORD["LegalDocumentRecord<br/>정확 명칭·ID/MST·시행일·조문 구조 검증"]
    JSON -->|형식·schema 검증 실패| XML["동일 조회 XML 요청<br/>fallback 사유 기록"]
    XML --> XMLVALID{"XML 정규화 성공?"}
    XMLVALID -->|아니오| FAIL
    XMLVALID -->|예| RECORD
    RECORD --> VERSION["조·항·호·목 파싱<br/>안정 ID·버전 키·parser version·SHA<br/>원문 포맷·출처 URL 보존"]
    VERSION --> DELETE["delHst 변경 preview<br/>출처 레코드 가용성 상태 계산"]
    DELETE --> BUNDLE["로컬 immutable update bundle<br/>base snapshot·문서·원문·삭제·필요 embedding ID"]
    BUNDLE --> CACHE["generate-cache --bundle<br/>본문 template SHA·profile 비교<br/>재사용 가능한 기존 벡터 재사용"]
    CACHE --> NEW["변경·누락 본문만 NVIDIA passage embedding<br/>2048차원 → 앞 512개 → L2 정규화<br/>bundle에 검증된 embedding 기록"]
    NEW --> APPLY["apply-prepared<br/>bundle schema·profile·벡터 coverage·base snapshot 검사"]
    APPLY --> CHANGE{"게시할 변경이 있는가?"}
    CHANGE -->|없음| NOOP["no-op 종료<br/>검색 gate 유지"]
    CHANGE -->|있음| UPLOAD["변경 원문을 private Storage에<br/>content-addressed immutable object로 선업로드"]
    UPLOAD --> TXA["Tx A / writer advisory lock<br/>base snapshot·gate 재확인<br/>corpus.search_ready=false commit"]
    TXA --> DRAIN["65초 drain"]
    DRAIN --> TXB["Tx B / writer advisory lock<br/>base snapshot 재검사<br/>문서·버전·조문·삭제 상태·벡터 일괄 반영"]
    TXB --> VERIFY["시간·parser·원문·벡터 coverage 등<br/>게시 결과 일관성 검사"]
    VERIFY --> OK{"검증 성공?"}
    OK -->|예| COMMIT["같은 Tx B에서 gate=true<br/>전체 commit → V1 runtime 검색에 노출"]
    OK -->|아니오·예외| ROLLBACK["Tx B rollback<br/>검색 gate는 닫힌 상태 유지"]
    APPLY -->|사전 검증 실패| FAIL
```

삭제 목록은 출처 레코드의 가용성을 다룬다. 법적 폐지 여부는 삭제 응답만으로 추론하지 않는다.
법령·버전·조문 원본은 공용 테이블에 저장하고, V1 runtime의 확정 벡터는 `provision_embeddings`에서 읽는다.
로컬 bundle과 embedding cache는 준비·운반 단계다.

| collector CLI 진입점 | 현재 코드의 분기 |
|---|---|
| `prepare-current` | Supabase 설정·전체 catalog·output·embedding profile 확인 후 반영 전 bundle 준비 |
| `apply-prepared` | Supabase와 bundle 필요. 그림의 게시 transaction 수행 |
| `preflight-current` | DIRECT_URL로 corpus와 선택적 bundle의 반영 준비 조건 검사 |
| `preview-current` | Supabase에서 sync run lock 안에 현재 버전 변경 preview 생성 |
| `sync-current` | Supabase이면 sync run lock 안에서 직접 동기화. mock 저장소이면 로컬 경로 실행 |
| `sync-history` | Supabase 경로는 활성화하지 않고 오류 종료. mock에서는 history 수집 경로 실행 |
| `status` | 설정된 Supabase 또는 mock 저장소 상태 출력 |

공식 URL filter는 HTTPS, `law.go.kr`·`www.law.go.kr`·`open.law.go.kr`, 기본 port 또는 443,
URL 내 username/password 없음 조건을 검사한다.

근거: [배치 진입점](apps/collector/ops/Sync-Corpus.ps1), [CLI](apps/collector/src/law_rag_collector/cli.py),
[Open API client](apps/collector/src/law_rag_collector/client.py), [파서](packages/law-rag-core/src/law_rag_core/parsers/law_json.py),
[준비 계산](apps/collector/src/law_rag_collector/prepared_update.py),
[게시 transaction](apps/collector/src/law_rag_collector/prepared_publisher.py),
[벡터 cache](apps/api/scripts/backfill_embeddings.py).

## 3. 질문 요청의 전체 제어 흐름

```mermaid
flowchart TD
    IN["POST /v1/questions"] --> SCHEMA["QuestionRequest 검증<br/>question 1~2000자·날짜·stage·mode·UUID<br/>context 최대 20턴·총 24576자"]
    SCHEMA --> AUTH["선택적 Bearer 인증<br/>사용자 또는 익명 owner scope"]
    AUTH --> REGISTER{"owner + client_request_id<br/>실행 task 등록 성공?"}
    REGISTER -->|중복| CONFLICT["409 동일 요청 처리 중"]
    REGISTER -->|성공| BUDGET["전체 52초 timeout<br/>provider correlation·diagnostics 초기화"]
    BUDGET --> MODE{"요청 mode / AI 가용성"}
    MODE -->|search_only·기능 꺼짐| E503["503 기능 비활성 / AI 이용 불가"]
    MODE -->|AI 불가·fallback 꺼짐| DATEFAIL["corpus·기준일 확인 후<br/>503 AI 이용 불가"]
    MODE -->|AI 사용 가능| QUOTA["계정 quota 검사<br/>기본 토글 false"]
    MODE -->|허용된 search_only 또는 AI 불가 fallback| DATE["corpus readiness·기준일 확인"]
    DATE --> SEARCHQ["search quota 검사"] --> RETRIEVE["검색 단계 → 그림 4"]
    QUOTA --> ROUTE["NVIDIA typed QuestionRouter<br/>8초 상한 + 남은 전체 예산"]
    ROUTE --> ROUTEK{"route"}
    ROUTEK -->|legal_search| LEGALDATE["corpus readiness·기준일 확인"]
    ROUTEK -->|clarification_required| GUIDE["추가 정보 안내 생성 → 그림 6"]
    ROUTEK -->|realtime_required·external_document_required| GUIDE
    ROUTE -->|timeout·오류| UNAVAIL["routing_unavailable<br/>routing_timeout / routing_provider_error"]
    UNAVAIL --> GUIDE
    LEGALDATE --> EMB{"embedding 활성·legacy capability 필요?"}
    EMB -->|예| VEC["query embedding<br/>5초 상한"]
    VEC -->|성공| RETRIEVE
    VEC -->|실패·timeout| NOVEC["embedding_failed=true<br/>query vector 없이 검색 계속"] --> RETRIEVE
    EMB -->|아니오| RETRIEVE
    RETRIEVE -->|실패·timeout·corpus 닫힘| SEARCHFAIL["503 검색 오류 / corpus_unready"]
    RETRIEVE --> SOURCE["공식 HTTPS source URL filter<br/>SearchTrace·parsing diagnostics 기록"]
    SOURCE --> FALLBACK["검색 결과 기반 fallback 응답 구성<br/>빈 근거면 no_evidence 또는 embedding_error"]
    FALLBACK --> AI{"use_ai?"}
    AI -->|아니오| SAVE["인증된 사용자만 최종 응답·diagnostics 저장"]
    AI -->|예| GENERATE["생성 근거 선택·초안·검증 → 그림 5"]
    GENERATE --> SAVE
    GUIDE --> SAVE
    SAVE --> OUT["QuestionResponse JSON"]
    BUDGET -.->|전체 timeout| TIMEOUT["503 전체 질문 시간 초과"]
    BUDGET -.->|task 취소| CANCELLED["499 질문 취소"]
    OUT --> CLEAN["finally task 등록 해제<br/>request timing·outcome 관측"]
    SEARCHFAIL --> CLEAN
    E503 --> CLEAN
    TIMEOUT --> CLEAN
    CANCELLED --> CLEAN
```

`require_supported_as_of_date`는 닫힌 gate·준비 불완전을 `503 corpus_unready`, 준비된 지원 범위 밖 날짜를
`422 unsupported_corpus_date`로 반환한다. 시작일은 현재 검색 가능한 버전의 시행일 최솟값, 종료일은 한국 날짜의 오늘이다.
날짜 검사는 AI 법령 경로에서 route 이후, 허용된 검색 전용 경로에서는 검색 전에 수행한다.
V1 application은 직접 조문 질의에서도 embedding 조건을 먼저 평가한다. repository가 이후 direct-path를 선택한다.

근거: [HTTP 요청 수명주기](apps/api/app/api/v1/questions.py), [V1 전체 application](apps/api/app/application/v1/answering.py),
[공용 요청 schema](packages/law-rag-core/src/law_rag_core/domain/schemas.py),
[기준일 gate](apps/api/app/main.py), [시간 계약](apps/api/app/domain/corpus_temporal_contract.py).

## 4. 직접 구현한 검색 분기

```mermaid
flowchart TD
    IN["search_with_trace<br/>question·as_of·limit=10·optional vector/profile"] --> PROFILE["vector와 profile 동시 제공 검사<br/>지원 profile 일치 검사"]
    PROFILE --> PARSE["조문 참조 파싱 + 검색어 정규화<br/>strict/minimum/anchor query 준비"]
    PARSE --> GATE["DB connection에서 corpus gate 재검사"]
    GATE --> REF{"조문 참조가 감지됐는가?"}
    REF -->|예| VALID{"알려진 법령명·유효한 참조인가?"}
    VALID -->|예| PATH["정확 문서명 + 요청 조·항·호·목 경로 SQL<br/>현재 parser·가용 버전·gate·기준일 필터"]
    VALID -->|아니오| EMPTYREF["빈 direct_path 결과"]
    PATH --> PATHOUT["요청 경로 순서·문서명·경로 정렬<br/>direct_path trace 반환"]
    EMPTYREF --> PATHOUT
    REF -->|아니오| VECK{"query vector가 있는가?"}
    VECK -->|예| DENSE["기준일 유효 population MATERIALIZED<br/>profile 일치 exhaustive exact cosine<br/>후보 수 min(max(limit×5,50),200)"]
    DENSE --> GROUP["같은 문서·조 단위 후보 중복 제거"]
    GROUP --> HAVE{"dense 후보 존재?"}
    HAVE -->|예| RESULT["rank 순위 유지·limit 적용<br/>SearchHit + SearchTrace 반환"]
    HAVE -->|아니오| STRICT["PGroonga 1: all_terms<br/>모든 term이 실제 일치하는 후보만 수용"]
    VECK -->|아니오| STRICT
    STRICT --> ALL{"수용 후보 존재?"}
    ALL -->|예| RESULT
    ALL -->|아니오| MIN["PGroonga 2: minimum_two<br/>최소 min(2, term 수) 일치 pool<br/>중복 query는 재실행 생략"]
    MIN --> ANCHOR["PGroonga 3: anchor_required<br/>pool에서 anchor + 최소 term 조건 적용<br/>필요하면 별도 anchored query"]
    ANCHOR --> FOUND{"anchor 수용 후보 존재?"}
    FOUND -->|예| RESULT
    FOUND -->|아니오| LAST["gate 재검사<br/>4: insufficient_evidence trace·빈 결과"]
    RESULT --> SOURCE["질문 application / 검색 endpoint의<br/>공식 source URL filter"]
    PATHOUT --> SOURCE
    LAST --> SOURCE
```

직접 참조가 감지되면 결과가 없어도 direct-path 결과로 끝난다. `minimum_two`는 후보 pool이며,
그 자체를 최종 답으로 반환하지 않고 anchor 조건으로 이어진다. dense 결과가 있으면 키워드 점수를 섞지 않는다.
`POST /v1/search`는 query vector를 만들지 않고 `repository.search(..., None)`를 호출하므로 direct-path 또는 키워드 경로를 사용한다.

근거: [실제 검색 SQL·trace](apps/api/app/adapters/postgres_repository.py),
[조문 참조 parser](apps/api/app/domain/provision_queries.py), [검색어 준비](apps/api/app/domain/search_queries.py),
[질문 검색 adapter 호출](apps/api/app/application/v1/retrieval.py), [검색 endpoint](apps/api/app/api/v1/corpus.py).

## 5. 생성 근거 선택 → 초안 → 인용 구조 검증

```mermaid
flowchart TD
    HITS["공식 URL filter를 통과한 hits"] --> SELECT["select_generation_hits<br/>순위상 최대 5개 조·기본 60000자<br/>하위 조각 있으면 중복 부모 header 제외"]
    SELECT --> PROMPT["build_messages_v2<br/>질문·기준일·사업 단계·대화 context<br/>C1..Cn 근거와 구조화 출력 계약"]
    PROMPT --> NIM["NvidiaNimAnswerer.answer<br/>guided_json + DraftAnswer schema<br/>Nemotron 3.5 Lightning 기본 모델"]
    NIM --> ATTEMPT{"호출·schema 처리 결과"}
    ATTEMPT -->|재시도 가능·예산 3초 이상| RETRY["기본 최대 3회<br/>같은 생성 deadline 안에서 재시도"] --> NIM
    ATTEMPT -->|402·429| QUOTA["AI quota exhausted 플래그 설정<br/>billing_or_quota_error"]
    ATTEMPT -->|timeout·기타 최종 실패| ERROR["generation_error"]
    QUOTA --> FALL{"search_only_enabled?"}
    ERROR --> FALL
    FALL -->|false 기본| E503["503 generation_failed"]
    FALL -->|true| FALLRESP["이미 확보한 검색 결과 fallback 저장·반환"]
    ATTEMPT -->|성공| CHECK["validate_draft<br/>근거 0건·action별 필수 필드 검사"]
    CHECK --> VALID{"인용 구조 유효?"}
    VALID -->|아니오| GROUND["grounding_failed"] --> FALL
    VALID -->|예| ACTION{"draft.action"}
    ACTION -->|clarification_required| CLAR["missing_information 안전 필드 선택<br/>원 질문 포함 재제출 안내 구성<br/>sections·checklist·citations 비움"]
    ACTION -->|기타 허용 action| BUILD["선택된 hits로 C1..Cn Citation 생성<br/>summary·scope·sections·checklist·action 조립<br/>안전 limitations 적용"]
    CLAR --> PERSIST["인증 시 저장 → 응답"]
    BUILD --> PERSIST
    FALLRESP --> PERSIST
```

| 검증 분기 | 현재 검사 |
|---|---|
| hits 없음 | `clarification_required`는 missing information 필요. 그 외에는 빈 sections/checklist의 `unanswerable`만 허용 |
| 추가 정보 필요 | missing information 존재 여부 |
| sections·checklist 모두 없음 | `unanswerable`만 허용 |
| 답변 본문 있음 | sections와 checklist 둘 다 존재해야 함. 각 항목의 citation ID는 비어 있지 않고 제공된 C1..Cn에 속해야 함 |
| 관측 | 모델 action과 checklist 기반 추정 action의 일치 여부, 근거 수·선택 문자 수·generation profile SHA 기록 |

이 경로의 `validate_draft`는 인용 참조와 필수 구조를 검사한다. 문장 의미·수치·단위 일치 검사 함수는 이 validator에서 호출하지 않는다.
근거가 0개인 AI 요청도 생성 단계에 들어갈 수 있고, 위 action별 규칙으로 결과를 제한한다.

근거: [근거 선택·prompt·validator](apps/api/app/adapters/openai_answerer.py),
[NVIDIA 생성·재시도](apps/api/app/adapters/nvidia_nim_answerer.py), [응답 조립](apps/api/app/application/v1/answering.py).

## 6. 검색을 실행하지 않는 안내 route

```mermaid
flowchart TD
    ROUTE{"QuestionRouter 결과"}
    ROUTE -->|clarification_required| CLAR["clarification_generation<br/>누락 사실 안내"]
    ROUTE -->|realtime_required| REAL["required_source_guidance_generation<br/>실시간 자료 확인 안내"]
    ROUTE -->|external_document_required| EXT["required_source_guidance_generation<br/>외부 문서 필요 안내"]
    ROUTE -->|routing_unavailable| BLOCK["blocked_answer_generation<br/>안전 reason code만 사용"]
    CLAR --> GEN["별도 안내 prompt로 NVIDIA 생성<br/>법령 검색·query embedding 없음"]
    REAL --> GEN
    EXT --> GEN
    BLOCK --> GEN
    GEN --> RESULT{"생성 결과"}
    RESULT -->|실패·timeout| FIXED["route_guidance_fallback"]
    RESULT -->|성공| KIND{"routing_unavailable?"}
    KIND -->|예| VALIDB["blocked_response_validation<br/>unanswerable·빈 sections/checklist"]
    KIND -->|아니오| VALID["validate_draft with empty hits"]
    VALIDB -->|실패| FIXED
    VALID -->|실패| FIXED
    VALIDB -->|통과| OUTPUT["mode=ai<br/>빈 근거·빈 법적 주장 목록"]
    VALID -->|통과| OUTPUT
    FIXED --> OUTPUT
    OUTPUT --> STORE["인증 시 최종 응답 저장"]
```

V1 추가 질문 안내는 원 질문·누락 항목을 포함한 재제출 형식이다. V2의 영속 case Workflow를 이 V1 경로에서 실행하지 않는다.

근거: [안내 생성](apps/api/app/application/v1/guidance.py),
[고정 안내·추가 질문 문구](apps/api/app/application/answering.py), [typed route](apps/api/app/domain/routing.py).

## 7. 요청 예산·취소·오류 관측

```mermaid
sequenceDiagram
    participant C as V1 클라이언트
    participant H as questions HTTP
    participant T as 프로세스 내 QuestionTaskRegistry
    participant A as V1 application
    participant P as NVIDIA / PostgreSQL
    C->>H: POST /v1/questions + client_request_id
    H->>T: register(owner, request_id, task)
    H->>A: 전체 52초 예산으로 실행
    A->>P: route / embed / retrieve / generate
    Note over A,P: stage timeout = min(stage 상한, 남은 시간 - 3초 reserve)
    alt 사용자 명시 취소
        C->>H: POST /v1/questions/{request_id}/cancel
        H->>T: 동일 owner의 task 취소
        T-->>H: 있으면 202, 없으면 404
        A-->>H: CancelledError
        H-->>C: 기존 질문 요청 499
    else 정상 또는 오류 응답
        P-->>A: 결과 또는 예외
        A-->>H: 응답 또는 application error
        H-->>C: JSON 또는 HTTP 오류
    end
    H->>T: finally unregister
    H->>H: request·stage timing / outcome 기록
```

| 설정 | 기본값 / 범위 |
|---|---|
| 전체 질문 / reserve | 52초 / 3초 |
| 라우팅 / query embedding / 검색 / 생성 상한 | 8초 / 5초 / 8초 / 40초. 각 단계는 전체 잔여 예산으로 더 짧아짐 |
| 생성 retry | 최대 3회, 402·429는 즉시 종료, 남은 생성 예산 3초 미만이면 재시도 생략 |
| 배포 함수 한도 | API Vercel 설정 `maxDuration=60` |
| 취소 상태 | V1 registry는 해당 프로세스의 실행 task를 보유 |
| 계정 quota | 기본 비활성. 활성화하면 AI 10회/일·검색 100회/일 기본값 사용 |
| 검색 전용 | API·Web 기본 `false`. 생성 실패·검증 거부를 기본 설정에서 자동 검색 전용 성공으로 반환하지 않음 |
| 관측 | correlation ID, stage outcome·시간·잔여 예산, provider attempt·upstream status·retry 여부. 오류 로그 mode에 따라 raw/redacted 처리 |

`generation-retry.ts`에는 V1용 55초·최대 3회 helper가 있으나, 현재 웹 `Home → askQuestion()` 호출 경로는
그 helper를 거치지 않는다. 따라서 이를 현재 V1 endpoint 내부 재시도나 V2 웹 재시도로 표시하지 않는다.

근거: [RequestBudget](apps/api/app/application/request_budget.py), [task registry](apps/api/app/application/question_tasks.py),
[설정](apps/api/app/settings.py), [배포 설정](apps/api/vercel.json), [provider 관측](apps/api/app/provider_observability.py).

## 8. 공통 인증·대화 이력·내보내기

```mermaid
flowchart TD
    WEB["Next.js Web"] --> LOGIN["Supabase Google OAuth / PKCE<br/>callback code 교환·세션 cookie 갱신"]
    LOGIN --> TOKEN["API 호출 시 access token을 Bearer로 전달"]
    TOKEN --> VERIFY["SupabaseAuth.verify_user<br/>PostgresIdentityRepository.ensure_profile"]
    VERIFY --> ERR["유효하지 않은 인증 401<br/>동의 필요 409·인증 서비스 장애 503"]
    VERIFY --> USER[("user_profiles·user_consents")]
    FINAL["V1/V2 최종 QuestionResponse"] --> LOGGED{"인증된 사용자?"}
    LOGGED -->|아니오| RESP["질문 이력 저장 없이 응답"]
    LOGGED -->|예| STRIP["저장 request에서 conversation_context 비움"]
    STRIP --> CONV["새 conversation 생성 또는<br/>본인 conversation의 turn_index 증가"]
    CONV --> HIST[("question_history<br/>request·response·diagnostics<br/>expires_at = 생성 + 1년")]
    HIST --> LIST["대화 목록·턴 cursor 페이지·질문 상세"]
    HIST --> EXPORT["소유 이력 검사 → checklist document<br/>Markdown / CSV / PDF bytes"]
    EXPORT --> TRACK[("checklist_exports 기록")]
    LIST --> WEB
    EXPORT --> WEB
    WEB --> DELETE["질문·대화·계정 삭제 API"]
    DELETE --> OWNER["본인 소유권 검사·관련 데이터 삭제<br/>계정은 Supabase Auth 사용자 삭제 포함"]
```

익명 최종 질문 **이력**은 저장하지 않는다. V2 실행·보완 case 저장은 별도 수명주기를 가지므로 V2 문서에서 다룬다.
DB 미설정 시 composition은 memory repository와 mock identity를 사용하고 collector state를 로드한다.
실제 인증 설정이 있으면 Supabase 검증을 사용하며 production mock 인증은 허용되지 않는다.

근거: [API 인증·저장](apps/api/app/api/dependencies.py), [계정·이력·내보내기 endpoint](apps/api/app/api/v1/account.py),
[영속 identity](apps/api/app/adapters/postgres_identity.py), [내보내기 렌더러](apps/api/app/application/checklist_exports.py),
[OAuth callback](apps/web/app/auth/callback/route.ts), [세션 proxy](apps/web/lib/supabase/proxy.ts).

## 9. API 및 데이터 경로 누락 점검표

| 진입점 | 처리·출력 |
|---|---|
| `POST /v1/questions` | 그림 3~6의 라우팅·검색·생성·검증·인증 시 저장 |
| `POST /v1/questions/{client_request_id}/cancel` | owner에 해당하는 현재 task 취소 |
| `POST /v1/search` | 입력·기준일 검사 → query vector 없는 검색 → source kind·공식 URL filter |
| `GET /v1/provisions/{id}` | 지원 기준일·gate 검사 → UUID 조문 조회 → 공식 URL 검사 → 없으면 404 |
| `GET /v1/documents/{id}/changes` | 빈 changes, `supported=false` 응답 |
| `GET /v1/corpus/status` | 전체 대상·지원 기간·content snapshot·gate 사유·AI 가용성·최근 sync |
| `GET /health` | 고정 health 상태 |
| `POST /v1/auth/mock/google` | 개발 mock 로그인, production에서는 차단 |
| `GET /v1/auth/me`, `POST /v1/auth/logout`, `DELETE /v1/account` | 인증·동의·logout·사용자 삭제 |
| `GET /v1/conversations`, `GET /v1/conversations/{id}/turns`, `DELETE /v1/conversations/{id}` | 소유 대화 cursor 조회·삭제 |
| `GET /v1/questions/history`, `GET/DELETE /v1/questions/history/{id}` | 소유 질문 이력 조회·삭제 |
| `GET /v1/questions/history/{id}/checklist` | format 검증·소유 이력 확인·파일 생성·내보내기 기록 |

| 데이터 | 읽기·쓰기 주체 |
|---|---|
| `legal_documents`, `document_versions`, `provisions` | collector가 게시, V1 검색·조문·상태가 읽음 |
| `embedding_profiles`, `provision_embeddings` | 검증된 V1 vector 게시·profile 일치 검색 |
| `runtime_flags` | corpus publisher가 gate 변경, API·검색 SQL이 읽음 |
| private Storage / 로컬 bundle | 공식 원문 보존 / 반영 전 준비·전달 |
| 계정·동의·대화·질문·quota·export | 공통 인증·identity adapter |

현재 코드 경로의 범위는 위 표와 그림 1~8로 나눴다. 테스트·평가·운영 CLI는 사용자 질문을 처리하는 runtime 호출선과
분리하며, 수집·벡터 게시 및 read-only 검색 경로는 각각 그림 2·4에 연결했다.
