# V2 아키텍처 — LlamaIndex 기반 RAG

기준 코드: `abfc8b663cfb482db4c8d3a0be50c033a8b11f7a` · 작성일: 2026-11-30 (KST)

현재 코드의 구성과 실제 호출·분기만 담는다. Mermaid 지원 Markdown 뷰어에서 각 그림을 볼 수 있다.
V2는 LlamaIndex의 ingestion·NVIDIAEmbedding·PGVectorStore·VectorStoreIndex·Clarification Workflow와,
직접 구현한 FastAPI 실행 제어·영속 상태·검증을 결합한 버전이다.
직접 구현한 V1 경로는 [ARCHITECTURE_V1.md](ARCHITECTURE_V1.md)에 있다.

## 1. 전체 구성 — LlamaIndex와 application의 연결

```mermaid
flowchart TB
    WEB["Next.js Home / askQuestion<br/>runV2Execution·요약 표시·최종 답변"]
    API["FastAPI V2 transport<br/>prepare / core / finalize / cancel / search"]
    PRE["보완 turn 해석 + prepare application<br/>route·활성 generation pin·검색·근거 동결"]
    WORK["LlamaIndexClarificationWorkflow<br/>per-run Context·step·typed Event"]
    CASE[("clarification_cases<br/>원 질문·누적 fact·version·owner·TTL")]
    INDEX["ActiveGenerationIndexProvider<br/>VectorStoreIndex.from_vector_store<br/>generation별 캐시·요청 pin"]
    RET["LlamaIndex retriever<br/>aretrieve + metadata filter"]
    EMB["NVIDIAEmbedding<br/>query / passage·2048차원 기본"]
    STORE["PGVectorStore<br/>generation별 물리 vector table"]
    VDB[("PostgreSQL pgvector<br/>data_law_rag_llamaindex_g_...")]
    CATALOG[("llamaindex_retrieval_generations<br/>llamaindex_generation_sources<br/>llamaindex_active_generation")]
    EXEC[("question_executions<br/>question_execution_events<br/>question_execution_issues")]
    SERVICE["V2QuestionExecutionService<br/>core / finalize·고정 근거만 사용"]
    COORD["QuestionPhaseCoordinator<br/>version claim·중복 방지·원자적 결과 저장"]
    CAP["동시 provider capacity lease<br/>기본 3 slots"]
    LLM["직접 구현 NvidiaNimAnswerer<br/>core / detail / clarification schema"]
    GROUND["직접 구현 grounding<br/>CitationRegistry / claim·fact 계약"]
    NIM["NVIDIA hosted NIM"]
    SHARED["V1 공통 repository·Supabase Auth<br/>corpus readiness·기준일·계정·최종 이력"]
    INGEST["LlamaIndex generation ingestion<br/>공통 공식 조문 → TextNode → pipeline"]

    WEB --> API --> PRE
    PRE --> WORK --> CASE
    PRE --> INDEX --> CATALOG
    INDEX --> RET --> EMB --> NIM
    RET --> STORE --> VDB
    PRE --> EXEC
    API --> SERVICE --> COORD
    COORD --> EXEC
    SERVICE --> CAP
    SERVICE --> LLM --> NIM
    SERVICE --> GROUND
    PRE --> SHARED
    SERVICE --> SHARED
    COORD -->|저장한 event만 SSE 공개| API
    API --> WEB
    INGEST --> EMB
    INGEST --> STORE
    INGEST --> CATALOG
```

메인 API는 V2 자원을 lazy 구성한다. DB URL·NVIDIA 설정이 없거나 활성 generation을 사용할 수 없으면 V2 검색은
`503 v2_search_not_ready`로 닫힌다. API의 generation store 생성은 `perform_setup=False`이며,
ingestion이 `perform_setup=True`로 새 generation table을 준비한다.

근거: [bootstrap](apps/api/app/bootstrap.py), [V2 transport](apps/api/app/api/v2/executions.py),
[서비스](apps/api/app/application/v2/phase_service.py), [활성 index](apps/law-rag-llamaindex/src/law_rag_llamaindex/query/active_index.py).

## 2. 공식 조문 → immutable retrieval generation 생성

```mermaid
flowchart TD
    OFFICIAL["공식 Open API JSON/XML 수집·파싱·공통 corpus 게시<br/>V1 문서 그림 2의 collector 경로"] --> BASE[("legal_documents<br/>document_versions·provisions")]
    CLI["python -m law_rag_llamaindex.ingest<br/>DB·NVIDIA 설정 검사"] --> READ["DatabaseProvisionReader.read<br/>공통 3개 테이블 JOIN → ProvisionRecord 목록"]
    BASE --> READ
    READ --> OLD["현재 active generation·source lineage 읽기"]
    OLD --> FP{"transform fingerprint 일치?"}
    FP -->|아니오·active 없음| ALL["모든 provision을 변경 대상으로 처리"]
    FP -->|예| HASH["provision fingerprint 비교<br/>unchanged / changed 분리"]
    ALL --> START["catalog.start<br/>UUID·서버 생성 table name<br/>status=building"]
    HASH --> START
    START --> TEXT["변경 provision → passage text<br/>문서명·경로·heading·content"]
    TEXT --> NODE["TextNode<br/>id=provision_id<br/>본문 SHA·출처·버전·효력 metadata"]
    NODE --> PIPE["IngestionPipeline<br/>transformations = NVIDIAEmbedding"]
    PIPE --> NIM["변경된 node만 passage embedding<br/>기본 2048차원·truncate END"]
    NIM --> WRITE["GenerationVectorWriter.write_nodes<br/>새 generation PGVectorStore.add"]
    WRITE --> COPY["unchanged source는 이전 generation에서<br/>DB-to-DB vector copy<br/>복사 수와 lineage의 node 수 대조"]
    COPY --> LINEAGE["record_sources<br/>source fingerprint·node count<br/>복사 원본 generation 기록"]
    LINEAGE --> PHYSICAL["물리 table 검증<br/>전체 node 수·고유 node ID 수·source 수<br/>필수 metadata 누락 0건"]
    PHYSICAL --> VERIFY["catalog.verify<br/>building → verified·검증 시각·count 기록"]
    VERIFY --> PUBLISH["단일 publish transaction<br/>advisory lock으로 active pointer 전환"]
    PUBLISH --> RETIRE["기존 rollback → retired<br/>기존 active → rollback<br/>새 verified → active"]
    RETIRE --> POINTER[("llamaindex_active_generation<br/>새 generation ID")]
    PIPE -.->|예외| FAIL["실패 stage 코드 기록<br/>후보 generation=failed<br/>기존 active pointer 유지"]
    WRITE -.->|예외| FAIL
    COPY -.->|예외| FAIL
    PHYSICAL -.->|예외| FAIL
    VERIFY -.->|예외| FAIL
    PUBLISH -.->|예외| FAIL
```

현재 변환은 **provision 하나당 TextNode 하나**다. `IngestionPipeline`의 transformation 목록에는 embedder가 들어간다.
`source_reader`는 공통 조문을 읽고, runtime의 기준일 필터는 검색 시 적용한다.
transform fingerprint에는 chunker version·embedding provider/model/profile·dimension이 들어간다.
같은 transform일 때만 이전 lineage와 source fingerprint를 이용해 벡터를 복사한다.

API는 요청 시점에 active pointer를 읽어 generation과 index를 함께 pin한다. 그 뒤 pointer가 바뀌어도
이미 pin한 index와 실행 기록에 동결한 근거를 사용한다.

근거: [ingest CLI](apps/law-rag-llamaindex/src/law_rag_llamaindex/ingest.py),
[ingestion 순서](apps/law-rag-llamaindex/src/law_rag_llamaindex/ingestion/service.py),
[source reader](apps/law-rag-llamaindex/src/law_rag_llamaindex/ingestion/source_reader.py),
[node 변환](apps/law-rag-llamaindex/src/law_rag_llamaindex/ingestion/transform.py),
[벡터 쓰기·검증](apps/law-rag-llamaindex/src/law_rag_llamaindex/ingestion/writer.py),
[publish·rollback transaction](apps/law-rag-llamaindex/src/law_rag_llamaindex/generation/repository.py).

## 3. 별도 관리 경로 — rollback·HNSW·호환 ingestion

```mermaid
flowchart LR
    OP["명시적 운영자 호출"] --> ROLL["catalog.rollback<br/>보존된 rollback generation만 허용"]
    ROLL --> TX["transaction + advisory lock<br/>기존 active를 rollback으로 변경<br/>대상 generation active·pointer 원자 전환"]
    OP --> HNSW["HnswIndexManager<br/>table name 검증<br/>enable / disable / status / ensure"]
    HNSW --> IDX[("고정 호환 table<br/>data_law_rag_llamaindex의 HNSW index")]
    COMPAT["호환 함수 run_ingestion 직접 호출"] --> RUN["ingestion_runs 시작"]
    RUN --> HASH["provision passage SHA와 기존 metadata SHA 비교"]
    HASH --> CHANGE["변경 node 삭제<br/>변경 본문 embedding·동일 table add"]
    CHANGE --> RESULT["completed / failed run 기록"]
```

CLI `main()`은 그림 2의 immutable generation 경로를 호출한다. 그림 3의 mutable `run_ingestion()`은 별도 호출 가능한 호환 함수다.
기본 `hnsw_kwargs=None`이다. `HnswIndexManager`의 table allowlist는 정확히 `law_rag_llamaindex`이며,
물리 table `data_law_rag_llamaindex`를 관리한다. generation별 table 이름은 이 manager의 allowlist에 포함되지 않는다.

근거: [HNSW 관리](apps/law-rag-llamaindex/src/law_rag_llamaindex/hnsw.py),
[호환 ingestion](apps/law-rag-llamaindex/src/law_rag_llamaindex/ingestion/service.py),
[store 구성](apps/law-rag-llamaindex/src/law_rag_llamaindex/store.py), [설정](apps/law-rag-llamaindex/src/law_rag_llamaindex/config.py).

## 4. prepare — 인증·보완 turn·멱등 키·근거 동결

```mermaid
flowchart TD
    IN["POST /v2/question-executions<br/>QuestionRequest + Idempotency-Key"] --> VALID["Pydantic 입력·헤더 검증<br/>선택적 인증·owner scope 계산"]
    VALID --> TURN["_prepare_clarification_turn<br/>Workflow 사용 가능 여부·첫 질문/후속 질문 분기<br/>그림 6"]
    TURN --> INPUT["PrepareQuestion<br/>payload·route_decision·clarification 결과"]
    INPUT --> EXP["expire 기존 execution<br/>owner + prepare idempotency key 조회"]
    EXP --> EXISTS{"기존 실행 존재?"}
    EXISTS -->|예| EVOLD["평가 binding이 있으면 기존 기록과 검사<br/>기존 실행·익명 capability 반환"]
    EXISTS -->|아니오| RES["V2 resources·active readiness 확인"]
    RES -->|미준비| NOTREADY["503 v2_search_not_ready"]
    RES --> QUOTA["mode별 quota 검사<br/>공통 corpus gate·지원 기준일 검사"]
    QUOTA --> ROUTE["기존 route_decision 재사용<br/>없으면 typed router<br/>search_only면 legal_search"]
    ROUTE --> PIN["active_provider.active<br/>generation + VectorStoreIndex pin"]
    PIN --> EVAL["평가 header가 있으면<br/>snapshot·generation binding 검사"]
    EVAL --> RK{"route == legal_search?"}
    RK -->|예| SEARCH["정규화한 현재 payload.question 검색<br/>그림 5·상위 10개 hits + last_sync"]
    RK -->|아니오| EMPTY["hits=[]·corpus_as_of=null<br/>query embedding·retrieval 생략"]
    SEARCH --> SELECT["terra 법령 route는 generation hits 선택<br/>최대 5조·기본 60000자"]
    EMPTY --> FREEZE["private_payload 구성<br/>request·hits·generation_hits·route·missing fields<br/>case policy·fact ID/status·transition metadata"]
    SELECT --> FREEZE
    FREEZE --> SECRET["request에서 clarification_capability 제외<br/>익명 execution capability hash 계산"]
    SECRET --> STORE["prepare_or_get 원자 저장<br/>generation_id·frozen C1..Cn·owner·version<br/>status=prepared·TTL 10분"]
    STORE --> RESP["execution_id·status·next_action<br/>익명이면 execution_capability"]
    EVOLD --> RESP
    EVAL -->|불일치| ERR409["409 evaluation_corpus_binding_mismatch"]
    VALID -.->|prepare 전체 57초 초과| ERR504["504 v2_prepare_timeout"]
```

호출 순서는 `transport의 보완 turn 준비 → service.prepare의 idempotency 조회`다.
일반 route에서도 V2 자원·공통 corpus 날짜 검사와 active generation pin을 수행하며,
`legal_search`일 때만 실제 벡터 검색을 실행한다.
평가용 header는 `X-Evaluation-Corpus-Snapshot`, `X-Evaluation-Generation-Id`이고 두 binding을 검사한다.

익명 execution capability는 secret·owner·멱등 키에서 유도한다. 저장소에는 그 hash를 저장하고,
후속 phase는 `X-Execution-Capability`를 통해 소유권을 확인한다. 보완 case capability와는 별도다.

근거: [prepare transport·보완 turn 진입](apps/api/app/api/v2/executions.py),
[prepare application](apps/api/app/application/v2/phase_service.py),
[영속 실행 repository](apps/api/app/adapters/postgres_question_execution.py),
[근거 동결 mapping](apps/api/app/application/v2/evidence.py).

## 5. LlamaIndex 검색의 정확한 실행 경계

```mermaid
flowchart TD
    Q["prepare: normalize_vector_search_query<br/>또는 POST /v2/search의 query"] --> ACTIVE["active pointer → generation catalog row<br/>generation별 index 캐시 선택"]
    ACTIVE --> PIN["VectorStoreIndex.from_vector_store<br/>명시적 embed_model·고정 PGVectorStore"]
    PIN --> RET["index.as_retriever<br/>top_k=min(limit×4,100)<br/>metadata effective_from LTE as_of"]
    RET --> EMB["NVIDIAEmbedding query embedding<br/>API 별도 query vector 생성 없음"]
    EMB --> DB["PGVectorStore vector query<br/>고정 generation 물리 table 조회"]
    DB --> MAP["NodeWithScore → SearchHit<br/>provision·document·버전·path·content·URL 복원"]
    MAP --> META{"metadata schema 유효?"}
    META -->|아니오| SKIP["후보 제외"]
    META -->|예| TIME{"from 존재·from ≤ as_of<br/>to 없음 또는 as_of < to?"}
    TIME -->|아니오| SKIP
    TIME -->|예| HITS["순위 유지·limit까지 수용"]
    HITS --> WHO{"호출 경로"}
    WHO -->|prepare| FREEZE["generation hit 선택 → frozen citations<br/>execution private payload 저장"]
    WHO -->|POST /v2/search| FILTER["source_kinds 요청 filter<br/>공식 source URL filter → SearchHit 목록"]
    COMPAT["호환 검색 search(store, embedder)"] --> CVEC["get_query_embedding 1회<br/>VectorStoreQuery + aquery"]
    CVEC --> MAP
```

`limit=10`이면 검색 단계는 최대 40개를 요청해 유효성 후처리 후 10개까지 반환한다.
query filtering은 `effective_from`을 DB에 전달하고 `effective_to`는 SearchHit 변환 후 다시 확인한다.
`POST /v2/search`는 V2 readiness와 공통 기준일을 확인한 뒤 검색한다.
`LlamaIndexLegalRepository`는 검색을 LlamaIndex에 맡기고 조문 단건·corpus 상태·last_sync·quota·쓰기 port는 공통 repository에 위임한다.

근거: [retriever](apps/law-rag-llamaindex/src/law_rag_llamaindex/query/retriever.py),
[active index provider](apps/law-rag-llamaindex/src/law_rag_llamaindex/query/active_index.py),
[검색 endpoint](apps/api/app/api/v2/search.py), [repository adapter](apps/api/app/adapters/llamaindex_repository.py).

## 6. 보완 질문 — LlamaIndex Workflow와 영속 case

```mermaid
flowchart TD
    TURN["_prepare_clarification_turn"] --> AVAILABLE{"Workflow 사용 가능?"}
    AVAILABLE -->|아니오| NONE["보완 grounding 없이 service.prepare"]
    AVAILABLE -->|예| CONT{"clarification_case_id 존재?"}
    CONT -->|아니오| ROUTE["먼저 typed router 호출<br/>오류면 routing_unavailable"]
    ROUTE --> REQUIRED{"clarification_required?"}
    REQUIRED -->|아니오| NOCASE["route_decision만 service에 전달"]
    REQUIRED -->|예| RUN["run_turn<br/>매 호출 새 Context·turn_state<br/>trusted in-memory serializer"]
    CONT -->|예| RUN
    RUN --> LOAD["load_case<br/>expire cases·case ID가 있으면 get_owned"]
    LOAD --> OWN{"owner·capability·expiry 유효?"}
    OWN -->|아니오| NOTFOUND["404 보완 질문 없음"]
    OWN -->|예| INTERPRET{"case 있음?"}
    INTERPRET -->|없음| FIRST["initial_judge.judge_initial<br/>필요 fact 후보·intent 구조화"]
    INTERPRET -->|있음| NEXT["continuation_extractor<br/>원 질문·미해결 fact·자유 문장<br/>submitted fact 값·상태·intent 구조화"]
    FIRST --> MERGE["validate_and_merge"]
    NEXT --> MERGE
    FIRST -->|provider 실패| SAFE["interim·남은 질문<br/>clarification_interpreter_unavailable<br/>완료 transition 없음"]
    NEXT -->|provider 실패| SAFE
    MERGE --> CREATE{"새 case?"}
    CREATE -->|예| NEWCASE["canonicalize_required_facts<br/>빈·중복 후보 제거·서버 ID 부여<br/>원 질문·날짜·stage·conversation·TTL 1일 저장"]
    CREATE -->|아니오| INTENT{"취소·새 질문 intent?"}
    INTENT -->|아니오| UPDATE["허용된 fact ID·JSON 값·상태 검증<br/>기존 case에 submitted fact 병합<br/>expected_version으로 저장"]
    INTENT -->|예| CANCEL["repository.cancel<br/>next_status 없음·interim"]
    NEWCASE --> POLICY{"select_policy"}
    UPDATE --> POLICY
    POLICY -->|request_answer_now| CONDITIONAL["conditional"]
    POLICY -->|blocking fact 모두 answered| FULL["full"]
    POLICY -->|나머지| INTERIM["interim"]
    INTERIM --> WAIT["next_status=waiting_for_user<br/>남은 fact 우선순위로 최대 5개 질문"]
    CONDITIONAL --> COMPLETE["next_status=completed<br/>추가 질문 없음"]
    FULL --> COMPLETE
    WAIT --> OUTCOME["ClarificationOutcome<br/>case·policy·question_format·next_status"]
    COMPLETE --> OUTCOME
    CANCEL --> OUTCOME
    SAFE --> OUTCOME
    OUTCOME --> PREPARE["case·next_status가 있으면<br/>grounding·transition metadata 동결"]
    PREPARE --> FINAL["검증된 finalize 응답 생성 후<br/>mark_waiting 또는 complete<br/>case expected_version 재검사"]
```

| 상태·경계 | 현재 코드 동작 |
|---|---|
| fact status | `unanswered`, `answered`, `declined`, `invalid`, `conflicting`, `no_longer_needed` |
| 남은 질문 | answered·declined·no_longer_needed 제외. 5개 초과 시 priority로 5개 선택 |
| full 가능성 | 모든 blocking fact가 `answered`일 때만 full |
| 저장 정본 | 원 질문·fact 값·출처 turn 등은 `clarification_cases` |
| execution에 넘기는 case 정보 | policy와 fact ID·blocking·status. fact 값은 `ClarificationGrounding.to_payload()`에 복사하지 않음 |
| 검색에 쓰는 질문 | prepare는 현재 `payload.question`을 검색 query로 전달 |
| 후속 생성 입력 | 동결한 현재 request·검색 hits·case의 ID/status 기반 grounding 계약 |
| 충돌 | case repository의 expected version과 owner·capability 검사로 stale 쓰기를 거부 |
| 공개 continuation | waiting 전이 후 case ID·question format·remaining count를 응답. capability는 화면·공개 대화 context에 표시하지 않음 |

case workflow의 policy와 route는 각각 전달된다. `policy=full` 또는 `conditional`이 route를 직접 `legal_search`로 변경하지는 않는다.
후속 turn에 사전 route 결정이 없으면 service가 현재 질문을 다시 route한다.

근거: [Workflow step 전체](apps/api/app/adapters/llamaindex_clarification_workflow.py),
[turn port·병합](apps/api/app/application/clarification_workflow.py),
[자유 문장 extractor](apps/api/app/adapters/llm_clarification_continuation.py),
[case domain](apps/api/app/domain/clarification.py), [영속 case](apps/api/app/adapters/postgres_clarification_case.py),
[frozen grounding](apps/api/app/application/v2/grounding.py).

## 7. core·finalize 공통 실행 조정·capacity·재전송

```mermaid
flowchart TD
    POST["POST execution/core 또는 execution/finalize"] --> AUTH["Bearer/익명 capability 확인<br/>expire → get_owned"]
    AUTH --> LOCAL{"현재 프로세스에 실행 task 있음?"}
    LOCAL -->|예| JOIN["기존 task join<br/>추가 provider admission 없음"]
    LOCAL -->|아니오| ADMIT["새 task는 start gate에서 대기<br/>새 provider phase라면 capacity lease 획득"]
    ADMIT --> SLOT{"slot 확보?"}
    SLOT -->|아니오| BUSY["SSE 시작 전 HTTP 503 system_busy"]
    SLOT -->|예·lease 불필요| START["gate open → QuestionPhaseCoordinator.run"]
    JOIN --> START
    START --> STATE{"현재 persisted status"}
    STATE -->|cancelled| CANCEL["cancelled event"]
    STATE -->|failed| FAILED["terminal event 조회<br/>필요하면 다른 phase의 실패 event 조회"]
    STATE -->|recovery_required| REPLAY["저장된 해당 phase event 반환"]
    STATE -->|이미 해당 phase 완료| REPLAY
    STATE -->|running·기한 이내| STATUS["현재 running status event<br/>provider 중복 호출 없음"]
    STATE -->|running·57초 이상 경과| RECOVER["version 검사 후 phase_recovery_required<br/>복구 오류 event 저장"] --> REPLAY
    STATE -->|시작 가능한 상태| CLAIM["claim_phase<br/>expected_version + 상태 전이<br/>finalize 이전 상태 함께 저장"]
    CLAIM --> WON{"claim 성공?"}
    WON -->|아니오| START
    WON -->|예| PRODUCE["DB transaction 밖에서<br/>core 또는 finalize producer 실행"]
    PRODUCE --> OUT{"producer 결과"}
    OUT -->|성공| TX["finish_phase 단일 transaction<br/>status·version·private payload·최종 response<br/>공개 event를 함께 저장"]
    OUT -->|ProviderAttemptsExhausted| PROVIDER["failed + provider_unavailable event"] --> TX
    OUT -->|그 외 core 예외| REPAIR["core_repair_required + phase_complete"] --> TX
    OUT -->|그 외 finalize 예외| ERROR["failed + phase_processing_failed event"] --> TX
    TX --> REPLAY
    REPLAY --> SSE["저장 event를 SSE로 직렬화"]
    CANCEL --> SSE
    FAILED --> SSE
    STATUS --> SSE
    SSE --> WEB["웹 event parser"]
    PRODUCE -.-> RELEASE["task done callback<br/>로컬 task 제거·capacity lease release"]
```

SSE는 모델 token을 그대로 스트리밍하는 경로가 아니다. transport가 phase task의 결과를 기다리고,
검증·저장된 event를 `text/event-stream`으로 전송한다. `summary`, `phase_complete`, `complete`, `status`, `error`,
`cancelled` event가 실행 결과에 따라 전달된다.
`asyncio.shield`는 HTTP 연결 취소와 phase task 취소를 구분한다. 명시적 cancel API는 DB 상태와 현재 프로세스의 task를 취소한다.

capacity는 새로운 terra `legal_search` core/finalize phase에만 획득하며, 기본 provider budget 55초·3 slots다.
이미 실행 중이거나 replay인 상태, 다른 route, 검색 전용 요청에는 새 provider lease를 얻지 않는다.

근거: [SSE·admission](apps/api/app/api/v2/sse.py), [phase 시작·shield·release](apps/api/app/application/v2/phase_service.py),
[coordinator](apps/api/app/application/question_phase_coordinator.py),
[영속 event·claim](apps/api/app/adapters/postgres_question_execution.py), [lease 저장소](apps/api/app/adapters/capacity_leases.py).

## 8. core — 검증된 요약만 공개

```mermaid
flowchart TD
    CORE["run_core"] --> LOAD["execution_request_and_hits<br/>동결 request·hits·corpus 시각 복원"]
    LOAD --> ROUTE{"route == legal_search?"}
    ROUTE -->|아니오| GUIDANCE["route_guidance_fallback<br/>결정적 요약·빈 인용<br/>used_safe_fallback=true"]
    ROUTE -->|예| AI{"terra + AI available?"}
    AI -->|아니오| SEARCH["동결 검색 결과 fallback<br/>used_safe_fallback=true"]
    AI -->|예| SELECT["동결 generation_hits 사용<br/>없으면 동일 선택 규칙으로 선택"]
    SELECT --> LLM["answer_core<br/>core prompt + CoreDraft<br/>보완 case면 ClarificationCoreDraft"]
    LLM --> PLAIN["일반 답변 요약의 쉬운 말 변환<br/>인용문은 보존"]
    PLAIN --> STRUCT["validate_core_draft<br/>summary·허용 C ID·action·missing information"]
    STRUCT -->|거부| EXCEPT["예외 → coordinator의 core repair 상태"]
    STRUCT -->|통과| ACTION{"action"}
    ACTION -->|clarification_required| CLAR["안전한 추가 질문 요약·빈 citation<br/>safe fallback 표시"]
    ACTION -->|unanswerable| EMPTY["법적 주장 없는 grounding fallback"]
    ACTION -->|fully/partially_answerable| CHECK{"case grounding 존재?"}
    CHECK -->|아니오| NUM["CitationRegistry 문장별 숫자·강도 표현 검사"]
    CHECK -->|예| CLAIM["grounded_claims<br/>summary target·claim kind·fact 상태·C ID 검사"]
    NUM --> PASS{"통과?"}
    CLAIM --> PASS
    PASS -->|아니오| REPAIR["core_repair_required<br/>phase_complete next_action=repair_core<br/>미검증 summary 공개 없음"]
    PASS -->|예| SAVE["core_answered<br/>verified_core·verified_core_citations 저장"]
    GUIDANCE --> SAVE
    SEARCH --> SAVE
    CLAR --> SAVE
    EMPTY --> SAVE
    SAVE --> EVENTS["summary event + phase_complete<br/>next_action=generate_detail"]
```

일반 `CoreDraft`의 쉬운 말 변환은 생성 후, 검증 전에 적용한다. 보완 case용 core는 별도 claim schema를 사용한다.
공개 저장 payload에서는 내부 `grounded_claims`를 제외한다.
안전 fallback은 별도 표시되어 일반 생성 문장 검증과 분기된다.

근거: [core 서비스](apps/api/app/application/v2/phase_service.py),
[core schema·prompt](apps/api/app/adapters/openai_answerer.py),
[생성 adapter·요약 변환](apps/api/app/adapters/nvidia_nim_answerer.py),
[grounding](apps/api/app/application/v2/grounding.py).

## 9. finalize — 상세 생성·검증·요약 보존·case 전이

```mermaid
flowchart TD
    F["run_finalize"] --> LOAD["동결 request·hits·verified_core 복원<br/>finalize_source_status로 repair 여부 확인"]
    LOAD --> REPAIR{"core_repair_required 출발?"}
    REPAIR -->|아니오| DETAIL["동결 근거로 response_from_frozen_evidence"]
    REPAIR -->|예| CASE{"case grounding 있음?"}
    CASE -->|없음| FORCE["검증된 core 없음<br/>grounding fallback 강제"]
    CASE -->|있음| RECORE["같은 동결 근거로 core 재생성<br/>claim·fact 계약 재검증"]
    RECORE -->|검증 성공| REPAIRED["repaired verified_core 저장 준비<br/>degraded 해제"] --> DETAIL
    RECORE -->|실패·일반 예외| FORCE
    DETAIL --> ROUTE{"법령 route + AI 요청?"}
    ROUTE -->|안내 route| GUIDE["결정적 route 안내 response"]
    ROUTE -->|검색전용·AI 불가| SEARCH["동결 검색 결과 fallback"]
    ROUTE -->|예| NIM["answer detail / clarification schema<br/>추가 retrieval 없음"]
    NIM --> STRUCT["validate_draft 구조 검사<br/>action별 추가 질문·unanswerable 처리"]
    STRUCT --> CASECHECK["case가 있으면 상세 모든 surface의<br/>grounded claim·fact·citation 계약 검사"]
    CASECHECK --> RESP["QuestionResponse 구성"]
    GUIDE --> RESP
    SEARCH --> RESP
    FORCE --> RESP
    NIM -->|ProviderAttemptsExhausted| UPSTREAM["coordinator: failed<br/>provider_unavailable"]
    RECORE -->|ProviderAttemptsExhausted| UPSTREAM
    DETAIL -->|기타 상세 생성·검증 예외| DEG["core_degraded_response<br/>검증된 core만 유지·상세 목록 비움<br/>core 없으면 grounding fallback"]
    RESP --> VERIFY["결정적 검색 fallback 동등성 확인<br/>일반 응답은 summary·section·checklist grounding"]
    VERIFY --> V{"검증 결과 / repair 경로"}
    V -->|일반 repair 출발| SAFE["최종 grounding_failed<br/>unanswerable·빈 인용·빈 상세"]
    V -->|일반 응답 거부| DEG
    V -->|허용| CORE["일반 AI 답변은 검증된 core summary·action 유지<br/>core가 추가 질문/불가면 안전 응답 적용"]
    DEG --> CHECKC{"답변 가능 action인데<br/>인용이 없는가?"}
    CHECKC -->|예| SAFE
    CHECKC -->|아니오| SAVE["인증 시 최종 이력 저장"]
    CORE --> TRANS{"case grounding + degraded 아님?"}
    TRANS -->|아니오| SAVE
    TRANS -->|예| CAS["case expected_version 확인<br/>mark_waiting / complete<br/>waiting이면 continuation 응답 구성"]
    CAS -->|성공| SAVE
    CAS -->|실패| DEG
    SAFE --> SAVE
    SAVE --> COMPLETE["PhaseResult target=completed<br/>complete event: response + normal/degraded"]
    COMPLETE --> TX["coordinator가 결과·상태·event 원자 저장<br/>SSE complete 공개"]
```

finalize가 보존하는 summary는 먼저 검증된 core다. 상세 생성·검증 실패가 일반 예외이면 요약만 보존하는 degraded 응답으로 갈 수 있다.
provider 호출이 `ProviderAttemptsExhausted`로 종료되면 이를 일반 상세 예외로 흡수하지 않고 coordinator의 `provider_unavailable`로 전달한다.
보완 case가 없는 core repair 출발은 최종적으로 법적 주장 없는 grounding fallback으로 끝난다.

근거: [run_finalize 전체](apps/api/app/application/v2/phase_service.py),
[fallback·문장 검증](apps/api/app/application/v2/grounding.py),
[provider 실패 분류](apps/api/app/adapters/nvidia_nim_answerer.py).

## 10. 인용·문장·case claim 검증 경계

```mermaid
flowchart TD
    HIT["prepare에서 선택한 generation_hits"] --> FREEZE["FrozenCitation<br/>C ID·quote·document_title·path"]
    FREEZE --> REG["CitationRegistry<br/>비어 있거나 중복된 ID 거부"]
    DRAFT["core / detail schema 검사"] --> CASE{"ClarificationGrounding 존재?"}
    CASE -->|없음| SENT["summary·section claim/explanation·checklist label<br/>각 문장을 마침표 등으로 분리"]
    SENT --> IDS["빈 문장·빈 citation·알 수 없는 ID 거부"]
    REG --> IDS
    IDS --> NUM["NFKC 정규화<br/>문장의 숫자 토큰이 인용 source 문자열에 포함되는지"]
    NUM --> STRONG["하여야 → 해야 정규화<br/>반드시·의무·금지·허용·모든·항상 등<br/>강도 표현이 source에 있는지"]
    CASE -->|있음| POLICY["policy=full이면 blocking fact 모두 answered"]
    POLICY --> CLAIM["비어 있지 않은 grounded_claims<br/>각 claim text·citation ID·kind 확인"]
    REG --> CLAIM
    CLAIM --> KIND{"claim_kind"}
    KIND -->|general_rule| GENERAL["required_fact_ids 없어야 함"]
    KIND -->|case_application| APPLY["참조 fact가 존재하고 모두 answered"]
    KIND -->|conditional| COND["참조 fact ID가 case에 존재"]
    GENERAL --> TARGET["surface와 index의 중복·누락 검사<br/>core: summary<br/>detail: summary + 모든 claim/explanation/label"]
    APPLY --> TARGET
    COND --> TARGET
    STRONG --> OUT["통과 또는 repair / degraded / grounding fallback"]
    TARGET --> OUT
```

일반 경로는 숫자 문자열·강도 표현 검사이고, case 경로는 claim 구조·fact 상태·surface coverage 검사다.
case 경로의 `claims_are_grounded`는 문장 의미를 quote와 비교하지 않는다.
`CitationRegistry`의 숫자 검사도 단위 변환이나 법적 의미의 동등성을 계산하는 방식은 아니다.

근거: [CitationRegistry](apps/api/app/domain/grounding.py), [case claim 규칙](apps/api/app/domain/clarification.py),
[core/detail target mapping](apps/api/app/application/v2/grounding.py), [구조 validator](apps/api/app/adapters/openai_answerer.py).

## 11. execution 상태 전이 — 코드의 모든 허용 edge

아래 상태도는 `domain/question_execution.py`의 허용 전이표를 그대로 나타낸다.
`next_action`은 prepared에서 generate_core, core_answered에서 generate_detail, core_repair_required에서 repair_core다.
나머지 상태의 phase 진행·replay·오류 처리는 coordinator가 담당한다.

```mermaid
stateDiagram-v2
    state "prepared" as PREPARED
    state "core_running" as CORE_RUNNING
    state "core_answered" as CORE_ANSWERED
    state "core_repair_required" as CORE_REPAIR_REQUIRED
    state "finalize_running" as FINALIZE_RUNNING
    state "phase_recovery_required" as PHASE_RECOVERY_REQUIRED
    state "completed" as COMPLETED
    state "failed" as FAILED
    state "cancelled" as CANCELLED
    state "expired" as EXPIRED
    [*] --> PREPARED
    PREPARED --> CORE_RUNNING
    PREPARED --> CANCELLED
    PREPARED --> EXPIRED
    PREPARED --> FAILED
    CORE_RUNNING --> CORE_ANSWERED
    CORE_RUNNING --> CORE_REPAIR_REQUIRED
    CORE_RUNNING --> PHASE_RECOVERY_REQUIRED
    CORE_RUNNING --> CANCELLED
    CORE_RUNNING --> FAILED
    CORE_RUNNING --> EXPIRED
    CORE_ANSWERED --> FINALIZE_RUNNING
    CORE_ANSWERED --> COMPLETED
    CORE_ANSWERED --> CANCELLED
    CORE_ANSWERED --> EXPIRED
    CORE_REPAIR_REQUIRED --> FINALIZE_RUNNING
    CORE_REPAIR_REQUIRED --> CANCELLED
    CORE_REPAIR_REQUIRED --> EXPIRED
    FINALIZE_RUNNING --> COMPLETED
    FINALIZE_RUNNING --> PHASE_RECOVERY_REQUIRED
    FINALIZE_RUNNING --> CANCELLED
    FINALIZE_RUNNING --> FAILED
    FINALIZE_RUNNING --> EXPIRED
    PHASE_RECOVERY_REQUIRED --> EXPIRED
    COMPLETED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]
```

## 12. 웹의 실제 호출·재연결·사용자 중지

```mermaid
sequenceDiagram
    participant U as 사용자
    participant W as Next.js Home / chat-state
    participant C as runV2Execution
    participant H as FastAPI prepare/core/finalize
    participant D as execution DB / case DB
    U->>W: 질문 또는 보완 질문에 자유 문장 답변
    W->>W: 입력 trim·한국 기준일·pending turn 구성
    W->>W: context 예산 선택·필요 시 새 대화로 rollover
    W->>C: 현재 질문·선택 context·conversation ID·case ID/capability
    C->>H: prepare + 새 Idempotency-Key + 선택 Bearer
    H->>D: 보완 turn·근거·generation·실행 상태 저장
    H-->>C: execution_id·next_action·익명 execution capability
    loop next_action이 complete가 될 때까지
        C->>H: generate_core면 core, generate_detail/repair_core면 finalize
        H->>D: claim·검증·결과와 event 저장
        H-->>C: 저장된 SSE event
        alt summary event
            C-->>W: onEvent(summary)
            W-->>U: 검증된 요약·상세 준비 표시
        else phase_complete
            C->>C: 알려진 next_action인지 검사·다음 phase 선택
        else complete
            C-->>W: 최종 QuestionResponse
            W->>W: pending turn 완료·continuation 갱신
            W-->>U: 결론·상세·체크리스트·근거 표시
        else 연결 종료·비 HTTP 오류
            C->>C: 같은 execution·phase로 bounded 재연결
        else HTTP 오류·error/cancelled event
            C-->>W: 안전 오류로 변환
            W-->>U: 오류 또는 중지 상태
        end
    end
    opt 사용자가 실행 중지
        U->>W: 중지
        W->>C: AbortSignal
        C->>H: DELETE execution + capability
        H->>D: owned execution cancelled
        H->>H: 현재 프로세스 phase task 취소
    end
```

재연결 helper의 기본 phase 대기 기준은 57초, 실패 재연결 허용 횟수는 3회이고 backoff는 `250 × 2^failedReconnects` ms다.
이 deadline은 재연결 반복 조건이며 각 `fetch`를 별도 강제 timeout으로 감싸지는 않는다.
명시적 HTTP 오류는 재연결하지 않으며 status-only 응답은 같은 phase를 다시 확인한다.
prepare가 끝나 execution ID를 받은 뒤의 중지에서 cancel API를 호출한다.

웹은 summary 이벤트에서 먼저 근거 있는 요약을 표시하고 complete에서 최종 응답으로 교체한다.
`reconcileClarification`은 waiting continuation을 보관하고, 최종 응답에 waiting continuation이 없으면 제거한다.
`stopPendingTurn`·`failPendingTurn`은 assistant 메시지 상태를 stopped/error로 바꾸며 기존 case 상태는 그대로 둔다.
새 대화와 context rollover는 `createChatSession`으로 새로운 대화 상태를 만든다.
case capability는 다음 요청의 transport 인자로 사용하고 assistant 응답 텍스트나 conversation context에 포함하지 않는다.

근거: [Home 제출·화면 상태](apps/web/app/page.tsx), [API client](apps/web/lib/api-client.ts),
[V2 프로토콜 client](apps/web/lib/v2-execution.ts), [대화·continuation state](apps/web/lib/chat-state.ts),
[답변 UI](apps/web/app/answer-view.tsx), [인용 UI](apps/web/app/citation-card.tsx).

## 13. 공유 인증·읽기 API·저장 수명주기

```mermaid
flowchart LR
    WEB["Web"] --> OAUTH["Supabase Google OAuth<br/>callback·cookie session 갱신"]
    WEB --> API["API Bearer 인증"]
    API --> AUTH["Supabase verify_user<br/>profile·동의·owner 확인"]
    AUTH --> FINAL["V2 finalize 최종 응답"]
    FINAL --> USER{"로그인?"}
    USER -->|예| HIST[("conversations·question_history<br/>저장 request context 비움·1년 expiry")]
    USER -->|아니오| RESPONSE["최종 질문 이력 저장 없음"]
    HIST --> READ["공통 /v1 대화·이력 조회<br/>삭제·Markdown/CSV/PDF 내보내기"]
    READ --> WEB
    API --> SHARED["공통 /v1 원문 조문·corpus 상태·health"]
    SHARED --> BASE[("공통 corpus repository")]
    PREP["익명/로그인 V2 prepare"] --> EXEC[("question_executions<br/>10분 expires_at")]
    PREP --> CASE[("clarification_cases<br/>1일 expires_at")]
    EXEC --> EXPIRE["prepare·phase 진입에서 expire<br/>만료 execution은 phase 접근 거부"]
    CASE --> CEX["Workflow load_case에서 expire<br/>owner·capability·status 검사"]
```

익명 최종 대화 이력을 저장하지 않는 것과, 익명 V2 실행·보완 case가 영속되는 것은 서로 다른 저장 경계다.
프로세스 재시작 후 execution/event는 PostgreSQL에 남고, 현재 프로세스의 phase task·활성 index cache는 메모리 객체다.
DB 없는 개발 환경에는 execution·case·capacity memory adapter가 있으나, V2 검색은 별도의 readiness gate를 통과해야 한다.

근거: [공통 인증·저장](apps/api/app/api/dependencies.py), [공통 계정 API](apps/api/app/api/v1/account.py),
[bootstrap](apps/api/app/bootstrap.py), [execution repository](apps/api/app/adapters/postgres_question_execution.py),
[case repository](apps/api/app/adapters/postgres_clarification_case.py).

## 14. API·데이터·예산 전체 점검표

| 진입점 | 실행 경로 |
|---|---|
| `POST /v2/question-executions` | 그림 4·6: 보완 turn·멱등 prepare·generation pin·검색·동결 |
| `POST /v2/question-executions/{id}/core` | 그림 7·8: 소유권·admission·claim·검증 요약·event 저장 |
| `POST /v2/question-executions/{id}/finalize` | 그림 7·9: 상세 또는 repair·검증·case 전이·최종 저장 |
| `DELETE /v2/question-executions/{id}` | 소유권 확인·DB 취소·현재 프로세스 task 취소, 성공 202·없음 404 |
| `POST /v2/search` | V2 readiness·공통 기준일 → 고정 active index 검색 → source kind·URL filter |
| 공통 `/v1` 계정·이력·원문·상태·health | V1 문서의 공통 API 표 및 이 문서 그림 13 |

| 데이터 | 역할·변경 시점 |
|---|---|
| 공통 공식 corpus 3개 테이블 | collector가 게시, V2 ingestion이 source로 읽음 |
| generation 물리 vector table | immutable 후보 생성·벡터 쓰기/복사 후 검증. runtime은 pin한 table 읽기 |
| `llamaindex_retrieval_generations` | source/transform fingerprint·status·source/node count·검증·게시 시각 |
| `llamaindex_generation_sources` | provision별 source fingerprint·node 수·복사 원본 계보 |
| `llamaindex_active_generation` | 단일 활성 generation pointer, publish·rollback에서 원자 변경 |
| `question_executions` | owner·멱등 키·capability hash·generation·상태/version·request/hits·frozen citations·검증 core·최종 response |
| `question_execution_events` | phase별 검증·저장된 공개 SSE event, replay의 정본 |
| `question_execution_issues` | 실행 단계 issue 저장 경로 |
| capacity lease | provider phase의 slot·기한, task 종료 후 release |
| `clarification_cases` | owner/capability·원 질문·fact 값/상태·대화·version·TTL |
| 계정·대화·질문·동의·export | V1과 공유하는 최종 사용자 이력과 계정 기능 |

| 경계 | 기본값·처리 |
|---|---|
| prepare timeout | 57초, 초과 시 504 |
| running phase 복구 판정 | updated_at + 57초가 경과한 running 상태를 다음 coordinator 접근에서 recovery required로 전이 |
| provider capacity budget / slots | 55초 / 3 |
| 생성 adapter budget·재시도 | 기본 40초·최대 3회. 402·429 즉시 종료, 잔여 3초 미만 재시도 생략 |
| V2 initial router | 기본 55초 budget·max_attempts=1로 composition 구성 |
| deployment function cap | 60초 |
| 질문 검색 / 생성 근거 | 검색 최대 10개 / 생성 선택 최대 5조·60000자 기본 |
| embedding dimension | V2 설정 기본 2048. profile·transform 계보에 설정 결박 |
| 안전 관측 | execution phase·provider attempt·correlation·안전 reason code·raw/redacted 오류 mode |

표의 timeout은 코드상 서로 다른 경계다. phase timestamp를 이용한 복구 판정과 provider budget·HTTP prepare timeout을
별도로 그렸으며, core/finalize 전체를 하나의 V1 요청 예산으로 묶지 않는다.
