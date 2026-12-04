/** V42: server-owned diagnostic, not LLM-generated candidate content. */
export function hasPartialProjectAnalysis(
  status: string | null | undefined,
  candidate: unknown,
): boolean {
  if (status !== 'REVIEWING' && status !== 'CONFIRMED') return false
  if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) return false
  const marker = (candidate as Record<string, unknown>).project_analysis_partial
  if (!marker || typeof marker !== 'object' || Array.isArray(marker)) return false
  const data = marker as Record<string, unknown>
  return (
    data.reason === 'PROJECT_SHORT_PAGE_LENGTH_EXHAUSTED' &&
    data.failed_chunk_count === 1 &&
    typeof data.failed_page_chunk_index === 'number' &&
    Number.isInteger(data.failed_page_chunk_index) &&
    data.failed_page_chunk_index >= 0 &&
    data.requires_review === true
  )
}

export const PARTIAL_PROJECT_TITLE = '부분 분석 완료 — 프로젝트 확인 필요'
export const PARTIAL_PROJECT_DESCRIPTION =
  '일부 프로젝트 분석 구간의 응답 길이 초과로 정보가 누락되었을 수 있습니다. ' +
  '정상 추출된 항목은 기존 방식대로 검토할 수 있습니다. 원본 문서와 비교해 주세요.'
export const PARTIAL_PROJECT_CONFIRM_DESCRIPTION =
  '일부 프로젝트 정보가 누락되었을 수 있습니다. 검토한 항목만 반영되며, ' +
  '누락된 정보는 확정 후 인력 상세 화면에서 추가·수정할 수 있습니다.'
