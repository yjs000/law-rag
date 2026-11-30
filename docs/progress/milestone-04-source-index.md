# 마일스톤 04: 원문·청크·버전 추적

기록일: 2026-11-30. Linear 진행보고의 마일스톤 완료 시점 수동 스냅샷이다.

[Linear Project Update](https://linear.app/zigu2357/project/근거-기반-법률-질의응답-dc2fbc7e069c/activity#project-update-8793cf29)

## 완료한 결과

- RAG-45·46: 비공개 원문·버전·스냅샷과 수집 이력 저장.
- RAG-47·48: 조·항·호·목·부칙의 원문 구간 복원과 LangChain Document 생성.
- RAG-49·50: PGVectorStore 4096차원 정확 검색, NVIDIA 임베딩과 공유 호출 제한·부분 실패 재처리.
- RAG-51·52: 재시작 시 저장 청크 재사용, 충돌·덮어쓰기 방지, 완료 스냅샷의 원자적 검색 전환.

구현은 [PR 11](https://github.com/yjs000/law-rag/pull/11)부터
[PR 21](https://github.com/yjs000/law-rag/pull/21)까지 main에 반영했다.
마지막 머지 커밋은 `c3e5004`다. 현재 로직은
[아키텍처 다이어그램](../../ARCHITECTURE_V2.md)에 기록한다.

## 검증과 범위

- API 307개 검사 통과. 실제 로컬 PostgreSQL·pgvector, 동시 조회·롤백·RLS 검사와 Ruff·format·mypy를 포함한다.
- 공식 법령 3건을 NVIDIA로 임베딩해 로컬 DB에서 청크 251개를 검증·전환했다. 스냅샷별 94·105·52개다.
- 내장 이미지가 있는 단위 1개는 원문·위치·제외 사유를 보존한다. 이미지 내용을 추정하거나 조용히 누락하지 않는다.
- 처리 변경은 `law-units-v2`와 새 ID로 구분한다. 기존 원문·vector는 삭제·덮어쓰지 않는다.
- 각 스냅샷을 새 Python 프로세스에서 재실행했을 때 추가 모델 호출은 0회였다.
- manifest·ready의 원자적 전환과 갱신 중 이전/이후 전체 자료 조회를 검증했다. Mermaid 31개 파싱·렌더링과 PR 웹/API 배포 검사가 통과했다.
- 운영 DB는 미적용이고 NVIDIA는 내부 개발·평가용이다. 이 완료는 법률 답변 정확성 평가가 아니다.

## 다음 연결

RAG-53·54·16에서 기준일·지원 범위와 준비된 snapshot을 적용하는 질의 검색기를 연결한다.
고정 평가셋·검색 기준선을 만든 뒤 구조화 생성과 인용 검증·화면을 진행한다.
저장 전 vector와 실패 시도 수의 메모리 상태를 영속 실행 이력으로 표시하지 않는다.
