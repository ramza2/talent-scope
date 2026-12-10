import { apiFetch, ApiError } from '@/api/client'
import { runDocumentVersionUpload, type VersionTarget } from './documentVersionUpload'

export type IdentityInfo = {
  name?: string | null
  company?: string | null
  phone?: string | null
  email?: string | null
}

export type DuplicateCandidate = {
  person_id: string
  name: string
  company?: string | null
  match_reasons: string[]
  score: number
}

export type UploadSession = {
  id: string
  status: string
  resolved_person_id?: string | null
  target_person_id?: string | null
  created_at: string
  expires_at?: string | null
  files: TempFileItem[]
  identity?: IdentityInfo | null
  duplicate_candidates?: DuplicateCandidate[]
}

export type TempFileItem = {
  temp_file_id: string
  original_filename: string
  file_size: number
  mime_type?: string | null
  extension?: string | null
  document_type_code?: string | null
  document_type_suggested?: boolean
  validation_status: string
  validation_message?: string | null
  sha256: string
}

export type DocumentListItem = {
  document_id: string
  document_group_id: string
  document_type_code: string
  document_type_name?: string | null
  title: string
  version_no: number
  is_latest: boolean
  document_date?: string | null
  original_filename: string
  extension?: string | null
  mime_type?: string | null
  file_size: number
  processing_status: string
  processing_error?: string | null
  preview_available: boolean
  uploaded_at: string
  deleted_at?: string | null
}

export type DocumentResolutionItem = {
  temp_file_id: string
  mode: 'NEW_GROUP' | 'NEW_VERSION'
  document_group_id?: string
  document_type_code?: string
  title?: string
}

function readCsrf(): string | undefined {
  const csrf = document.cookie
    .split(';')
    .map((p) => p.trim())
    .find((p) => p.startsWith('ts_csrf='))
    ?.slice('ts_csrf='.length)
  return csrf ? decodeURIComponent(csrf) : undefined
}

export function createUploadSession(targetPersonId?: string | null) {
  return apiFetch<{ data: UploadSession }>('/upload-sessions', {
    method: 'POST',
    body: JSON.stringify({ target_person_id: targetPersonId ?? null }),
  })
}

export function getUploadSession(sessionId: string) {
  return apiFetch<{ data: UploadSession }>(`/upload-sessions/${sessionId}`)
}

/** Safe parse for upload responses (nginx may return HTML on 413). */
export function parseUploadResponseBody(text: string): unknown {
  const trimmed = text.trim()
  if (!trimmed) return null
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    return { detail: trimmed.slice(0, 200) }
  }
}

export const UPLOAD_PAYLOAD_TOO_LARGE_MESSAGE =
  '업로드 용량이 서버 허용 한도를 초과했습니다. 개별 파일은 최대 50MB이며, 여러 파일을 한 번에 올리면 전체 요청 크기가 커질 수 있습니다. 파일 수를 줄이거나 용량을 줄인 뒤 다시 시도해 주세요.'

export function buildUploadSessionFilesError(
  status: number,
  text: string,
): ApiError {
  if (status === 413) {
    return new ApiError(`API ${status}`, status, {
      detail: UPLOAD_PAYLOAD_TOO_LARGE_MESSAGE,
      code: 'UPLOAD_PAYLOAD_TOO_LARGE',
    })
  }
  const body = parseUploadResponseBody(text)
  return new ApiError(`API ${status}`, status, body)
}

export async function uploadSessionFiles(sessionId: string, files: File[]) {
  const form = new FormData()
  for (const file of files) {
    form.append('files', file)
  }
  const csrf = readCsrf()
  const response = await fetch(`/api/v1/upload-sessions/${sessionId}/files`, {
    method: 'POST',
    credentials: 'include',
    headers: csrf ? { 'X-CSRF-Token': csrf } : undefined,
    body: form,
  })
  if (response.status === 204) {
    return { data: [] as TempFileItem[] }
  }
  const text = await response.text()
  if (!response.ok) {
    throw buildUploadSessionFilesError(response.status, text)
  }
  const body = parseUploadResponseBody(text)
  return body as { data: TempFileItem[] }
}

export function patchTempFile(sessionId: string, fileId: string, documentTypeCode: string) {
  return apiFetch<{ data: TempFileItem[] }>(
    `/upload-sessions/${sessionId}/files/${fileId}`,
    {
      method: 'PATCH',
      body: JSON.stringify({ document_type_code: documentTypeCode }),
    },
  )
}

export function deleteTempFile(sessionId: string, fileId: string) {
  return apiFetch<void>(`/upload-sessions/${sessionId}/files/${fileId}`, {
    method: 'DELETE',
  })
}

export function cancelUploadSession(sessionId: string) {
  return apiFetch<void>(`/upload-sessions/${sessionId}`, { method: 'DELETE' })
}

export function identifyUploadSession(sessionId: string) {
  return apiFetch<{ data: { upload_session_id: string; status: string } }>(
    `/upload-sessions/${sessionId}/identify`,
    { method: 'POST', body: JSON.stringify({}) },
  )
}

export function resolveUploadSession(
  sessionId: string,
  body:
    | {
        mode: 'LINK_EXISTING'
        person_id: string
        document_resolution: DocumentResolutionItem[]
      }
    | {
        mode: 'CREATE_NEW'
        identity: {
          name: string
          company?: string | null
          phone?: string | null
          email?: string | null
        }
        document_resolution: DocumentResolutionItem[]
      },
) {
  return apiFetch<{
    data: {
      person_id: string
      document_ids: string[]
      profile_version: number
      upload_session_id: string
      reused_document_ids?: string[]
    }
  }>(`/upload-sessions/${sessionId}/resolve`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export type PromoteExistingPersonDocumentItem = {
  file: File
  documentTypeCode: string
  title?: string
}

/** Existing-person attach: one session → one upload → per-file type → one resolve. */
export async function promoteExistingPersonDocuments(opts: {
  personId: string
  items: PromoteExistingPersonDocumentItem[]
  mode?: 'NEW_GROUP'
}) {
  const session = await createUploadSession(opts.personId)
  const sessionId = session.data.id
  try {
    const files = opts.items.map((item) => item.file)
    const uploaded = await uploadSessionFiles(sessionId, files)
    if (uploaded.data.length !== opts.items.length) {
      throw new Error(
        '업로드된 파일 수가 선택한 파일 수와 일치하지 않습니다.',
      )
    }
    // Index/order mapping only — never match by filename.
    for (let i = 0; i < uploaded.data.length; i += 1) {
      await patchTempFile(
        sessionId,
        uploaded.data[i].temp_file_id,
        opts.items[i].documentTypeCode,
      )
    }
    return resolveUploadSession(sessionId, {
      mode: 'LINK_EXISTING',
      person_id: opts.personId,
      document_resolution: uploaded.data.map((file, i) => ({
        temp_file_id: file.temp_file_id,
        mode: opts.mode ?? 'NEW_GROUP',
        document_type_code: opts.items[i].documentTypeCode,
        title: opts.items[i].title ?? file.original_filename,
      })),
    })
  } catch (error) {
    try {
      await cancelUploadSession(sessionId)
    } catch {
      /* best-effort cleanup */
    }
    throw error
  }
}

export function listPersonDocuments(
  personId: string,
  opts?: { includeDeleted?: boolean },
) {
  const q = opts?.includeDeleted ? '?include_deleted=true' : ''
  return apiFetch<{ data: DocumentListItem[] }>(`/people/${personId}/documents${q}`)
}

export function getDocument(documentId: string) {
  return apiFetch<{ data: DocumentListItem & { person_id: string; sha256: string } }>(
    `/documents/${documentId}`,
  )
}

/** Append one file to the explicitly selected existing document group. */
export function promoteDocumentVersion(target: VersionTarget, file: File, isCurrent: () => boolean) {
  return runDocumentVersionUpload(target, file, isCurrent, {
    getDocument,
    createSession: createUploadSession,
    uploadFiles: uploadSessionFiles,
    resolveSession: resolveUploadSession,
    cancelSession: cancelUploadSession,
  })
}

export function deleteDocument(documentId: string) {
  return apiFetch<void>(`/documents/${documentId}`, { method: 'DELETE' })
}

export function restoreDocument(documentId: string) {
  return apiFetch<{ data: DocumentListItem }>(`/documents/${documentId}/restore`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}

export function documentDownloadUrl(documentId: string) {
  return `/api/v1/documents/${documentId}/download`
}

/** Preview URL; optional pageNo appends `#page=N` for valid positive integers only. */
export function documentPreviewUrl(
  documentId: string,
  pageNo?: number | null,
) {
  const base = `/api/v1/documents/${documentId}/preview`
  if (
    typeof pageNo === 'number' &&
    Number.isInteger(pageNo) &&
    pageNo >= 1
  ) {
    return `${base}#page=${pageNo}`
  }
  return base
}

export async function downloadDocumentBlob(documentId: string): Promise<Blob> {
  const csrf = readCsrf()
  const response = await fetch(documentDownloadUrl(documentId), {
    method: 'GET',
    credentials: 'include',
    headers: csrf ? { 'X-CSRF-Token': csrf } : undefined,
  })
  if (!response.ok) {
    const text = await response.text()
    let body: unknown = null
    try {
      body = text ? JSON.parse(text) : null
    } catch {
      body = text
    }
    throw new ApiError(`API ${response.status}`, response.status, body)
  }
  return response.blob()
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function matchReasonLabel(reason: string): string {
  const map: Record<string, string> = {
    EMAIL_EXACT: '이메일 일치',
    PHONE_EXACT: '전화번호 일치',
    NAME_EXACT: '이름 일치',
    COMPANY_EXACT: '회사 일치',
    NAME_COMPANY_EXACT: '이름+회사 일치',
  }
  return map[reason] ?? reason
}
