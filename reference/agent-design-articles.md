# 에이전트 설계 참고 아티클

공식 모델 개발사의 아티클을 설계 근거로 모은다. 확인일: 2026-11-30 (KST).
발행일은 연결한 공식 웹페이지의 표기를 기준으로 한다.

항상 적용할 프로젝트 규칙은 [AGENTS.md](../AGENTS.md) 5절에서 관리한다.
아래의 **핵심 내용**은 출처의 요약이고, **프로젝트 적용**은 그 내용을 이 프로젝트에 적용한 설계 방향이다.
특정 회사의 SDK·호스팅·모델 사용을 의무화하지 않는다. 구현 API는 선택한 라이브러리 버전의 공식 문서를 확인한다.

## 1. OpenAI — A practical guide to building agents

- URL: https://openai.com/business/guides-and-resources/a-practical-guide-to-building-ai-agents/
- 웹페이지 발행일: 2026-01-15
- 핵심 내용: 모델·도구·지침을 기본 구성으로 삼고 단일 에이전트의 능력을 먼저 검증한다.
  명확한 종료 조건과 사람 개입을 마련하고, 품질 기준선을 만든 뒤 작은 모델로 비용·지연을 줄일 수 있는지 평가한다.
- 프로젝트 적용: 법률 검색·웹 검색·추가 질문을 가진 단일 에이전트로 시작한다.
  호출·재시도 예산과 사람 확인 경계를 정하고, 평가 기준을 통과하는 범위에서 모델과 비용을 최적화한다.

## 2. Anthropic — Building effective agents

- URL: https://www.anthropic.com/research/building-effective-agents
- 발행일: 2024-12-19
- 핵심 내용: 코드가 경로를 정하는 workflow와 모델이 실행을 판단하는 agent를 구분한다.
  단순한 구성에서 시작하고, 추가 복잡성이 실제 효과를 내는지 확인한다.
- 프로젝트 적용: 권한·공식 출처·기준일·답변 검증은 코드로 보장하고,
  검색 질의와 추가 조사 선택은 모델에 맡긴다. 멀티에이전트는 측정된 필요가 있을 때 도입한다.
- 참고 범위: 기본 설계 원칙을 참고한다. 라이브러리·제품 선택은 최신 공식 문서와 함께 판단한다.

## 3. Anthropic — Writing effective tools for agents — with agents

- URL: https://www.anthropic.com/research/writing-tools-for-agents
- 발행일: 2025-09-11
- 핵심 내용: 도구의 목적·이름·설명·반환 문맥을 명확히 하고 토큰 효율을 고려한다.
  실제 에이전트 평가를 통해 도구의 사용성과 성능을 개선한다.
- 프로젝트 적용: 법률 검색과 웹 검색의 역할을 구분한다.
  도구 결과에 근거 ID·출처·버전·조항·원문 위치를 포함하고 반환량을 제한한다.
  단건 도구 테스트와 실제 질의에서의 도구 선택을 함께 검증한다.

## 4. Anthropic — Effective context engineering for AI agents

- URL: https://www.anthropic.com/research/effective-context-engineering-for-ai-agents
- 발행일: 2025-09-29
- 핵심 내용: 지침·도구·외부 데이터·대화 이력을 포함해 모델에 전달할 문맥 전체를 관리한다.
  문맥은 유한한 자원이므로 필요한 정보의 선택·검색·압축이 중요하다.
- 프로젝트 적용: 매 턴 원본 대화 전체를 전달하지 않고 현재 질문·확인된 사실·필요한 근거를 선택한다.
  요약에서 빠진 내용도 원본 기록에서 다시 확인할 수 있게 한다.

## 5. Anthropic — The components of agent memory

- URL: https://www.anthropic.com/research/components-of-agent-memory
- 발행일: 2026-11-06
- 핵심 내용: 기록·기억 노트·표현·주입 문맥을 구분하고, 경험에서 유용한 기억을 선택·정리·정정하는 방식을 설명한다.
  기억의 양 자체보다 무엇을 보존하고 어떻게 활용하는지가 중요함을 실험으로 살펴본다.
- 프로젝트 적용: 원본 대화, 사용자 확인 사실, 미확인 정보, 모델 추정을 구분한다.
  기억에는 출처·확인 상태를 연결하고 정정 경로를 둔다. 과거 답변을 현재 법률의 근거로 사용하지 않는다.
- 참고 범위: 글의 실험은 법률 답변의 정확성을 입증하지 않는다. 자동 기억 정리 기능은 필요와 효과를 확인한 뒤 검토한다.

## 6. Anthropic — Scaling Managed Agents: Decoupling the brain from the hands

- URL: https://www.anthropic.com/research/managed-agents
- 발행일: 2026-04-08
- 핵심 내용: 세션 기록·실행 루프·도구 실행 환경을 분리하고 안정된 인터페이스로 연결한다.
  복구 가능한 세션 저장과 모델의 현재 context window를 별도 책임으로 다룬다.
- 프로젝트 적용: 대화·사람 확인 대기 상태를 요청 처리 객체의 메모리에만 두지 않는다.
  실행이 중단되거나 서버가 재시작돼도 영속 기록에서 재개하고, 현재 프롬프트는 그 기록에서 필요한 부분을 선택한다.
- 참고 범위: 책임 분리 원칙을 적용한다. 별도 서비스·sandbox·분산 실행 환경을 처음부터 추가하는 근거로 삼지 않는다.

## 7. Anthropic — Demystifying evals for AI agents

- URL: https://www.anthropic.com/research/demystifying-evals-for-ai-agents
- 발행일: 2026-01-09
- 핵심 내용: 입력과 성공 기준을 고정하고 최종 출력·실행 과정·실제 결과를 구분해 평가한다.
  다중 턴과 도구 사용의 실패가 누적될 수 있으므로 반복 가능한 평가를 개발 과정에 둔다.
- 프로젝트 적용: 작은 고정 평가셋에서 근거 검색, 인용과 적용 대상·날짜·수치·단위,
  추가 질문 후 누적 사실 유지, 승인·취소·실패·재개를 검증한다.
  자동 구조 검사와 내용의 정확성 평가를 구분하고 비용·지연도 함께 측정한다.

## 8. Google — 4 engineering patterns behind the strongest AI Agents Challenge submissions

- URL: https://developers.googleblog.com/4-engineering-patterns-behind-the-strongest-ai-agents-challenge-submissions/
- 발행일: 2026-09-02
- 핵심 내용: 목적에 맞게 제한된 도구, 이벤트 기반 독립 작업 병렬화,
  같은 품질 기준을 적용하는 fallback, 비용을 고려한 라우팅 사례를 소개한다.
- 프로젝트 적용: 도구 결과를 필요한 정보로 제한하고, 서로 의존하지 않는 작업만 병렬화한다.
  모델 교체·fallback은 공통 검증 경계를 거치게 한다. 라우팅 최적화는 실제 요청 분포와 평가 결과로 결정한다.
- 참고 범위: 사례의 성능·비용 수치를 우리 서비스의 예상값으로 사용하지 않는다.
  MCP 서버·이벤트 버스·다단계 라우터를 일괄 도입하지 않는다.


## 9. NVIDIA — Nemotron 3 Ultra 모델 카드·API 계약

- URL: https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/modelcard
- API: https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/apireference
- 확인일: 2026-12-01
- 핵심 내용: 추론 비활성·효율 추론·전체 추론을 구분한다. 모델 카드의 효율 추론은
  `enable_thinking=true`, `medium_effort=true`로 요청한다.
- 프로젝트 적용: 생성 어댑터의 모드 변환을 실제 SDK 요청 payload로 검사한다.
  모드·토큰·시간을 기록하고 법률 주장·예외의 내용 평가를 별도로 수행한 뒤 기본값을 선택한다.
  모델 소개나 벤치마크를 이 프로젝트의 정확성 보장으로 사용하지 않는다.


## 10. Vercel — 함수 실행 시간과 스트리밍

- URL: https://vercel.com/docs/functions/configuring-functions/duration
- URL: https://vercel.com/docs/functions/streaming-functions
- 확인일: 2026-12-02
- 핵심 내용: Fluid Compute의 Hobby 함수 기본·최대 실행 시간은300초다. 개별 함수 설정이 실제 한도를 결정하며 스트리밍 자체가 전체 실행 시간 제한을 없애지는 않는다.
- 프로젝트 적용: 현재 API의 Fluid 활성화와 배포된 Python 함수 timeout300초를 원본 API·CLI로 확인했다. 사용자5분 한도 안에 생성·정본 검증·전송·정리 여유를 배분한다. 공개 SSE는 진행 상태와 검증 완료 결과만 전달하며 모델은 기존 SDK 단일 응답 경로를 재사용한다.

## 11. LangGraph — Persistence·Fault tolerance·Interrupts

- URL: https://docs.langchain.com/oss/python/langgraph/persistence
- URL: https://docs.langchain.com/oss/python/langgraph/fault-tolerance
- URL: https://docs.langchain.com/oss/python/langgraph/interrupts
- 확인일: 2026-12-02
- 핵심 내용: 체크포인터로 실행 상태를 저장하고 중단·실패 후 재개한다. 재실행될 수 있는 단계에는 멱등성과 이미 완료한 작업의 결과 보존이 필요하다.
- 프로젝트 적용: 현재 짧은 RAG는 단일 SSE 요청을 유지한다. 사람 확인·재접속 복구·다단계 장기 실행은 기존 프로젝트2의 run/thread 식별자·소유권·상태 버전과 영속 체크포인트에 연결한다. 단계마다 HTTP를 무조건 나누거나 새 워크플로 서비스를 중복 도입하지 않는다. 체크포인트가 이미 실행 중인 단일 외부 모델 호출을 자동으로 이어준다고 가정하지 않는다.

## 12. OpenAI — Background mode / Vercel — Durable Workflows

- URL: https://developers.openai.com/api/docs/guides/background
- URL: https://vercel.com/docs/workflows
- 확인일: 2026-12-02
- 핵심 내용: OpenAI background 요청은 응답 ID로 완료를 조회하는 공급자 관리 비동기 패턴이다. Vercel Workflows는 단계·대기·재개 상태를 관리하며 Python 지원도 제공한다.
- 프로젝트 적용: 장기 작업의 대안 비교 자료로 사용한다. NVIDIA가 동일한 background 계약을 제공한다고 가정하거나 모델 제공자를 바꾸지 않는다. 현행 LangGraph·PostgreSQL과 중복되는 서비스·저장·과금·로그 범위를 추가할 근거가 없어 지금 도입하지 않는다. 단순 phase 요청 분리는 호출 합계 시간을 나눌 뿐, 한 번의 모델 호출이 함수 제한보다 긴 문제의 해결책으로 보지 않는다.


## 13. NVIDIA — 같은 제공자의 모델 후보 비교

- URL: https://build.nvidia.com/nvidia/nemotron-3.5-super-vl-120b-a12b/modelcard
- URL: https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b/modelcard
- 확인일: 2026-12-02
- 핵심 내용: Super VL은 텍스트·문서 이해를 포함한 에이전트용 모델이며 추론 모드를 설정할 수 있다. Lightning은 효율적인 추론·에이전트 작업을 위한 모델이다. 공개 벤치마크나 모델 크기가 한국어 법률 답변의 정확성을 보장하지 않는다.
- 프로젝트 적용: 현재 Ultra를 유지한다. 사용자 결정으로 비교 범위가 정해지면 같은 고정22문항·공식 근거·5분·40RPM·최대2회·의미 검토 기준으로 평가하고, 기준을 충족한 경우에만 기본 모델 변경을 검토한다. 모델 목록에 나타난 사실과 실제 생성 권한·품질 검증을 구분한다.
