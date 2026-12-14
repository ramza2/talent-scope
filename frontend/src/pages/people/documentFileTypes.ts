export type FileDocTypeState = {
  documentTypeCode?: string
  source: 'manual' | 'suggested' | null
}

type FileDocTypeInput = {
  uid: string
  name?: string
  originFileObj?: { name: string }
}

type DocTypeMap = Record<string, FileDocTypeState>

/** High-confidence filename rules aligned with backend _suggest_doc_type; no DOC-OTHER fallback. */
export function suggestDocTypeFromFilename(filename: string): string | undefined {
  const lower = filename.toLowerCase()
  const mapping: Array<[readonly string[], string]> = [
    [['이력서', 'resume', 'cv'], 'DOC-RESUME'],
    [['경력기술', 'career'], 'DOC-CAREER'],
    [['프로필', 'profile'], 'DOC-PROFILE'],
    [['자격', 'cert'], 'DOC-CERT'],
    [['kosa', '경력증명'], 'DOC-KOSA'],
    [['포트폴리오', 'portfolio'], 'DOC-PORTFOLIO'],
    [['학력', 'diploma', '졸업'], 'DOC-EDU'],
  ]
  for (const [keys, code] of mapping) {
    if (keys.some((key) => lower.includes(key))) return code
  }
  return undefined
}

/** Derive current choices from manual overrides and current active codes. */
export function mergeFileDocTypeState(
  files: readonly FileDocTypeInput[],
  prev: Readonly<DocTypeMap>,
  activeCodes: ReadonlySet<string>,
): DocTypeMap {
  const next: DocTypeMap = Object.create(null)
  for (const file of files) {
    const existing = prev[file.uid]
    if (existing?.source === 'manual') {
      // Explicit clears and inactive manual codes stay manual. The active-code
      // check at submission prevents an inactive choice from being uploaded.
      next[file.uid] = existing
      continue
    }
    const name = file.name || file.originFileObj?.name || ''
    const suggested = suggestDocTypeFromFilename(name)
    next[file.uid] = suggested && activeCodes.has(suggested)
      ? { documentTypeCode: suggested, source: 'suggested' }
      : { documentTypeCode: undefined, source: null }
  }
  return next
}

/** Remove overrides for files removed from the controlled file list. */
export function retainManualFileDocTypes(
  files: readonly FileDocTypeInput[],
  prev: Readonly<DocTypeMap>,
): DocTypeMap {
  const next: DocTypeMap = Object.create(null)
  for (const file of files) {
    const existing = prev[file.uid]
    if (existing?.source === 'manual') next[file.uid] = existing
  }
  return next
}

/** Manual clear is intentional; do not silently suggest another type. */
export function setManualFileDocType(
  prev: Readonly<DocTypeMap>,
  uid: string,
  documentTypeCode: string | undefined,
): DocTypeMap {
  return { ...prev, [uid]: { documentTypeCode, source: 'manual' } }
}
