/** Synthetic display contracts; these are not official answers or legal gold. */
import type { SourceDetail } from '../../src/api/sources.ts'
import { sourceDetail } from './source.ts'

export type ReferenceKind =
  'administrative_rule' | 'agency_guidance' | 'agency_notice'
export function referenceSourceDetail(
  kind: ReferenceKind,
  quote = '합성 참조 원문😀',
): SourceDetail {
  const base = sourceDetail(quote)
  const normative = kind === 'administrative_rule'
  const notice = kind === 'agency_notice'
  const path = normative ? ['AdmRulService', '조문내용', 1] : []
  return {
    ...base,
    item: {
      ...base.item,
      evidence: {
        ...base.item.evidence,
        source_kind: kind,
        source_id: normative
          ? 'administrative_rule:33702'
          : notice
            ? 'agency_notice:knrec:6323'
            : 'agency_guidance:knrec:housing_faq:1',
        version: normative ? '2100000274034' : '2'.repeat(64),
        title: normative
          ? '합성 행정규칙'
          : notice
            ? '합성 사업 공고'
            : '합성 주택지원 안내',
        source_url: normative
          ? 'https://www.law.go.kr/LSW/admRulInfoP.do?admRulSeq=2100000274034'
          : notice
            ? 'https://www.knrec.or.kr/biz/pds/notice/view.do?no=6323'
            : 'https://www.knrec.or.kr/biz/faq/faq_list02.do?depth_1=A010000&depth_2=A010100&page=1',
        effective_from: normative ? '2025-12-24' : null,
        published_on: notice ? '2026-03-17' : null,
        item_reference_day: !normative && !notice ? '2024-08-22' : null,
        observed_state: normative ? null : notice ? 'closed' : 'unknown',
        location: {
          ...base.item.evidence.location,
          article: normative ? '제1조' : null,
          label: normative ? null : '합성 안내 문단',
        },
      },
      source_format: normative ? 'JSON' : 'HTML',
      unit_path: path,
      locations: [
        {
          ...base.item.locations[0],
          source_path: path,
          hierarchy: normative
            ? [
                {
                  kind: 'article',
                  number: '1',
                  branch_number: null,
                  title: null,
                },
              ]
            : [],
          kind: normative ? 'field' : 'html_projection',
          html_start: normative ? null : 10,
          html_end: normative ? null : 100 + [...quote].length * 2,
          text_projection: normative ? null : 'knrec-html-text-v1',
        },
      ],
      verified_current_on: normative ? '2026-12-01' : null,
    },
  }
}
