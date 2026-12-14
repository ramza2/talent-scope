export type VersionTarget = {
  personId: string
  documentId: string
  groupId: string
  typeCode: string
  versionNo: number
}

type TargetDocument = {
  person_id: string
  document_id: string
  document_group_id: string
  document_type_code: string
  version_no: number
  is_latest: boolean
  deleted_at?: string | null
}

type VersionResolveBody = {
  mode: 'LINK_EXISTING'
  person_id: string
  document_resolution: [{
    temp_file_id: string
    mode: 'NEW_VERSION'
    document_group_id: string
    document_type_code: string
  }]
}

type ResolveData = {
  person_id: string
  document_ids: string[]
  profile_version: number
  upload_session_id: string
  reused_document_ids?: string[]
}

type VersionUploadDeps = {
  getDocument: (id: string) => Promise<{ data: TargetDocument }>
  createSession: (personId: string) => Promise<{ data: { id: string } }>
  uploadFiles: (id: string, files: File[]) => Promise<{ data: { temp_file_id: string; validation_status: string }[] }>
  resolveSession: (id: string, body: VersionResolveBody) => Promise<{ data: ResolveData }>
  cancelSession: (id: string) => Promise<unknown>
}

export class VersionUploadUncertainError extends Error {}
export class VersionUploadValidationError extends Error {}

export function matchesVersionTarget(target: VersionTarget, row: TargetDocument): boolean {
  return row.person_id === target.personId &&
    row.document_id === target.documentId &&
    row.document_group_id === target.groupId &&
    row.document_type_code === target.typeCode &&
    row.version_no === target.versionNo &&
    row.is_latest === true && !row.deleted_at
}

/** Use the existing session protocol. No identity job, no manual analysis, no retry. */
export async function runDocumentVersionUpload(
  target: VersionTarget,
  file: File,
  isCurrent: () => boolean,
  deps: VersionUploadDeps,
) {
  const requireCurrent = () => {
    if (!isCurrent()) throw new VersionUploadValidationError('조회 대상 또는 권한이 변경되었습니다.')
  }
  const requireTarget = async () => {
    requireCurrent()
    const response = await deps.getDocument(target.documentId)
    requireCurrent()
    if (!matchesVersionTarget(target, response.data)) {
      throw new VersionUploadValidationError('최신 문서가 변경되었습니다. 목록을 새로고침하고 다시 선택해 주세요.')
    }
  }

  if (!target.personId || !target.documentId || !target.groupId || !target.typeCode ||
      !Number.isInteger(target.versionNo) || target.versionNo < 1 || !file.name || file.size <= 0) {
    throw new VersionUploadValidationError('등록 대상 또는 파일 정보가 올바르지 않습니다.')
  }
  await requireTarget()
  requireCurrent()
  const session = await deps.createSession(target.personId)
  const sessionId = session.data.id
  if (!sessionId) throw new VersionUploadUncertainError('업로드 세션을 확인할 수 없습니다. 목록을 확인해 주세요.')

  try {
    requireCurrent()
    const uploaded = await deps.uploadFiles(sessionId, [file])
    const item = uploaded.data[0]
    if (uploaded.data.length !== 1 || !item?.temp_file_id ||
        !['VALID', 'DUPLICATE'].includes(item.validation_status)) {
      throw new VersionUploadValidationError('업로드된 파일을 확인할 수 없습니다.')
    }
    await requireTarget()
    requireCurrent()
    const result = await deps.resolveSession(sessionId, {
      mode: 'LINK_EXISTING',
      person_id: target.personId,
      document_resolution: [{
        temp_file_id: item.temp_file_id,
        mode: 'NEW_VERSION',
        document_group_id: target.groupId,
        document_type_code: target.typeCode,
      }],
    })
    const data = result.data
    if (data.person_id !== target.personId || data.upload_session_id !== sessionId ||
        data.document_ids.length !== 1 || !data.document_ids[0] ||
        (data.reused_document_ids ?? []).some((id) => id !== data.document_ids[0])) {
      throw new VersionUploadUncertainError('등록 응답을 확인할 수 없습니다. 중복 등록하지 말고 목록을 확인해 주세요.')
    }
    return result
  } catch (error) {
    // Cancel only our session, only with the original actor. A committed
    // RESOLVED session cannot be cancelled by the existing backend.
    if (!isCurrent()) {
      throw new VersionUploadUncertainError('권한 또는 화면이 변경되었습니다. 등록 결과와 임시 세션을 확인해 주세요.')
    }
    try {
      await deps.cancelSession(sessionId)
    } catch {
      throw new VersionUploadUncertainError('등록 또는 임시 세션 정리 결과를 확인할 수 없습니다. 중복 등록하지 말고 목록을 확인해 주세요.')
    }
    throw error
  }
}
