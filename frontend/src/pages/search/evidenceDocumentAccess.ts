type EvidenceDocumentMetadata = {
  document_id: string
  version_no: number
  original_filename: string
  preview_available: boolean
  deleted_at?: string | null
}

export type EvidenceDocumentAccess =
  | { kind: 'unavailable' }
  | { kind: 'mismatch' }
  | { kind: 'ready'; documentId: string; filename: string; preview: boolean; deleted: boolean }

/** Resolve only the document version cited by the evidence, never the latest version. */
export function resolveEvidenceDocument(
  documentId: string | null | undefined,
  versionNo: number | null | undefined,
  metadata: EvidenceDocumentMetadata | null | undefined,
  role: 'ADMIN' | 'USER',
): EvidenceDocumentAccess {
  if (!documentId || !metadata) return { kind: 'unavailable' }
  if (
    metadata.document_id !== documentId ||
    (versionNo != null && metadata.version_no !== versionNo)
  ) return { kind: 'mismatch' }
  if (!metadata.original_filename || (metadata.deleted_at && role !== 'ADMIN')) {
    return { kind: 'unavailable' }
  }
  return {
    kind: 'ready',
    documentId,
    filename: metadata.original_filename,
    preview: metadata.preview_available === true,
    deleted: Boolean(metadata.deleted_at),
  }
}

/** One explicit download at a time per session/document, including across evidence rows. */
export function createEvidenceDownloadGate() {
  const active = new Set<string>()
  return async (key: string, task: () => Promise<void>): Promise<boolean> => {
    if (active.has(key)) return false
    active.add(key)
    try {
      await task()
      return true
    } finally {
      active.delete(key)
    }
  }
}
