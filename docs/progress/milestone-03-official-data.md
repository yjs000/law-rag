# 마일스톤 03: 공식 법령 수집·검증

기록일: 2026-11-30. Linear 진행보고의 마일스톤 완료 시점 수동 스냅샷이다.

[Linear Project Update](https://linear.app/zigu2357/project/근거-기반-법률-질의응답-dc2fbc7e069c/activity#project-update-31b1c95d)

## 완료한 결과

- RAG-39·40: 공식 목록·본문 API, 고정된 법령 버전 조회, 페이지 완전성·속도·용량 경계.
- RAG-41·42: JSON 도메인 검증, 검증 실패 시 같은 버전의 안전한 XML 폴백.
- RAG-45·46: 원문 스냅샷과 버전, 수집 실행·항목 상태의 저장 기반.
- RAG-43·44: 범위 지정 수집, 항목별 성공·실패, 실패 항목 재시도, 중복 실행 방지와 중단 복구.

구현은 [PR 7](https://github.com/yjs000/law-rag/pull/7)부터
[PR 14](https://github.com/yjs000/law-rag/pull/14)까지 main에 반영했다.
마지막 머지 커밋은 `da09cef`다. 현재 로직은 루트
[아키텍처 다이어그램](../../ARCHITECTURE_V2.md)에 기록한다.

## 검증과 범위

- API 182개 검사 통과. 실제 로컬 PostgreSQL 통합 검사와 Ruff·format·mypy를 포함한다.
- 실제 공식 법령 3건을 별도 로컬 개발 DB에 수집했다. 성공 실행 재시도가 같은 실행을 반환하는 것을 확인했다.
- 실패 항목만 재처리, 재시도 계보 최대 3회, 제공자 Retry-After, 시간 예산, 동시 재시도·중단 복구를 검증했다.
- 아키텍처 Mermaid 21개를 파싱·렌더링했다. PR 14의 웹·API Preview 배포 검사가 통과했다.
- 운영 DB에 스키마·자료를 적용하지 않았다. 배포가 마이그레이션이나 수집을 자동 실행하지 않는다.

## 다음 연결

RAG-47·48에서 조·항·호와 부칙의 위치를 추적하고 LangChain 청크를 만든다.
RAG-51·52의 적재 멱등성·검색 공개 전환은 아직 완료 범위에 포함하지 않는다.
NVIDIA는 사용자 결정에 따라 내부 개발·평가용으로 유지한다. 계정 표시 40 RPM은
임베딩·생성 합산 상한으로 취급한다. 최신 모델 검증과 실행 제약은
[Linear 모델 검증 문서](https://linear.app/zigu2357/document/nvidia-nim-선정-모델-검증-46863cebb639)에 둔다.
