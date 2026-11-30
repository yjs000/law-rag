# 마일스톤 01: 답변 범위와 기준 계약

기록일: 2026-12-01 KST. Linear 진행보고의 완료 시점 수동 스냅샷이다.

[Linear Project Update](https://linear.app/zigu2357/project/근거-기반-법률-질의응답-dc2fbc7e069c/activity#project-update-ab9e223b)

## 완료한 결과

- RAG-1: 일반 사용자의 태양광 자가소비·발전사업 지원 범위, 현재 기준 표시·과거 사건 시점 확인 정책.
- RAG-2·28·29: 질문·근거·답변과 진행·완료·실패·취소 계약. 출처·날짜·인용 위치 검증과 시스템 실패 구분.
- RAG-3·30·31·32: Python·FastAPI 설정·오류 경계·검증 명령, NVIDIA의 선정 모델과 내부 개발·평가 연결 검증.
- RAG-4·33·34: React·TypeScript·Vite, 최소 공통 CSS·모바일·키보드 구조, TanStack Query 조회 상태, HTTP 전송 경계·실제 브라우저 검사 명령.

총11개 이슈를 완료했다. 웹 기반의 마지막 반영은
[PR37](https://github.com/yjs000/law-rag/pull/37)·[PR38](https://github.com/yjs000/law-rag/pull/38),
main `f48f2e2`다. 현재 로직은 루트 [아키텍처](../../ARCHITECTURE_V2.md)에 기록한다.
지원 정책의 정본은 [Linear 문서](https://linear.app/zigu2357/document/a781a288b071)다.

## 검증과 범위

- 최신 API556개 검사·Ruff·format·mypy 통과. 별도 로컬 PostgreSQL·pgvector 검사를 포함한다.
- Node24 웹 lint·strict type·단위15개·프로덕션 빌드와 Chromium 화면3개 검사 통과.
- 280·375·768·1440px 가로 넘침, 본문 이동 초점, 진행 중 중복 방지, 정상·실패·수동 재시도 확인.
- Mermaid47개 파싱·렌더링 통과. 합성 화면 응답은 테스트에만 두며 실제 API·모델 결과와 구분한다.
- NVIDIA는 내부 개발·평가용이다. 계정에서 확인한40RPM을 설정으로 관리하고 임베딩·생성·배치·재시도가 공유한다. 낮은 실제 제한·429 cooldown을 존중하고 유료/다른 모델로 자동 전환하지 않는다.
- 운영 AI는 disabled, Preview는 DB·모델·법령 인증값을 받지 않는다. 운영 DB migration·자료 초기화는 실행하지 않았다.
- API 최신 배포는 Vercel 일일 배포 한도로 검증 대기다. 로컬 검증을 운영 배포 성공으로 표시하지 않는다.

## 다음 연결

웹 질문 입력·진행/취소·답변·인용 확인 화면을 후속 이슈에서 연결한다.
고정 평가 질문22개는 RAG-35에서 사용자 우선순위 검토 대기다.
공식 정답 근거 확정·의미 정확성 기준선은 완료하지 않았으며 이 마일스톤의 계약 검증과 구분한다.
