/** Synthetic contract data only; this is not an official source or legal gold case. */
export function sourceDetail(quote = '검사원문') {
  return {
    as_of: '2026-12-01',
    item: {
      evidence: {
        evidence_id: 'e:00000000-0000-4000-8000-000000000101',
        source_id: 'test-source',
        version: 'test-v1',
        title: '화면 검사용 출처',
        source_url: 'https://www.law.go.kr/LSW/lsInfoP.do?lsId=000299',
        effective_from: '2000-01-01',
        effective_until: null,
        location: { article: '제1조', start: 0, end: [...quote].length },
        quote,
      },
      version_id: '00000000-0000-4000-8000-000000000201',
      snapshot_id: '00000000-0000-4000-8000-000000000301',
      raw_sha256: '0'.repeat(64),
      manifest_sha256: '1'.repeat(64),
      source_format: 'JSON',
      unit_path: ['법령', '조문', 0],
      locations: [
        {
          chunk_start: 0,
          chunk_end: [...quote].length,
          source_path: ['법령', '조문', 0, '조문내용'],
          source_start: 0,
          source_end: [...quote].length,
          hierarchy: [
            {
              kind: 'article',
              number: '1',
              branch_number: null,
              title: '화면 검사 조문',
            },
          ],
        },
      ],
      source_checked_at: '2026-11-30T15:01:00Z',
      verified_current_on: '2026-12-01',
    },
  }
}
