export type UploadStage = 'session' | 'files' | 'types' | 'target' | 'resolve' | 'cleanup'
export type UploadProgress = { stage: UploadStage; completed?: number; total?: number }
export type RegistrationSummary = { documentIds: string[]; newCount: number; reusedCount: number }

const extensions = ['hwp', 'hwpx', 'docx', 'pdf', 'pptx', 'jpg', 'jpeg', 'png', 'doc', 'ppt', 'xls', 'xlsx']
export const DOCUMENT_UPLOAD_ACCEPT = extensions.map((ext) => '.' + ext).join(',')

export class DocumentUploadUncertainError extends Error {}
export class DocumentUploadInputError extends Error {}

export function documentFileIssue(file: { name: string; size: number } | undefined): string | null {
  if (!file || !file.name) return '파일 정보를 확인할 수 없습니다.'
  if (!Number.isFinite(file.size) || file.size <= 0) return '빈 파일은 등록할 수 없습니다.'
  const ext = file.name.includes('.') ? file.name.split('.').at(-1)?.toLowerCase() : undefined
  if (!ext || !extensions.includes(ext)) return '지원하지 않는 파일 형식입니다.'
  return null
}

export function uploadProgressLabel(progress: UploadProgress): string {
  switch (progress.stage) {
    case 'session': return '업로드 세션 준비 중'
    case 'files': return '파일 전송 및 서버 검증 중'
    case 'types': return `문서 종류 저장 중 (${progress.completed ?? 0}/${progress.total ?? 0})`
    case 'target': return '등록 대상 및 최신 버전 확인 중'
    case 'resolve': return '문서 등록 확정 중'
    case 'cleanup': return '임시 업로드 세션 정리 중'
  }
}

type RegistrationData = {
  person_id: string
  upload_session_id: string
  document_ids: string[]
  reused_document_ids?: string[]
}

export function summarizeRegistration(data: RegistrationData, personId: string, sessionId: string, expectedCount: number): RegistrationSummary {
  const ids = data.document_ids
  const reused = data.reused_document_ids ?? []
  if (data.person_id !== personId || data.upload_session_id !== sessionId ||
      !Number.isInteger(expectedCount) || expectedCount < 1 ||
      !Array.isArray(ids) || ids.length !== expectedCount ||
      ids.some((id) => typeof id !== 'string' || !id) || new Set(ids).size !== ids.length ||
      !Array.isArray(reused) || new Set(reused).size !== reused.length ||
      reused.some((id) => !ids.includes(id))) {
    throw new DocumentUploadUncertainError('등록 응답을 확인할 수 없습니다. 중복 등록하지 말고 문서 목록을 확인해 주세요.')
  }
  return { documentIds: [...ids], newCount: ids.length - reused.length, reusedCount: reused.length }
}

export function countDocumentProcessing(
  rows: readonly { document_id: string; processing_status: string; deleted_at?: string | null }[],
  documentIds?: readonly string[],
) {
  const requested = documentIds === undefined ? null : new Set(documentIds)
  const seen = new Set<string>()
  const counts = { uploaded: 0, processing: 0, ready: 0, failed: 0, other: 0, unavailable: 0 }
  for (const row of rows) {
    if (row.deleted_at || seen.has(row.document_id) || (requested && !requested.has(row.document_id))) continue
    seen.add(row.document_id)
    switch (row.processing_status) {
      case 'UPLOADED': counts.uploaded++; break
      case 'PROCESSING': counts.processing++; break
      case 'READY': counts.ready++; break
      case 'FAILED': counts.failed++; break
      default: counts.other++
    }
  }
  counts.unavailable = requested ? requested.size - seen.size : 0
  return counts
}
