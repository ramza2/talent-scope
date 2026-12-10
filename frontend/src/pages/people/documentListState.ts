export type DocumentListFilters = {
  keyword: string
  type: string
  status: string
  sort: 'newest' | 'oldest'
  view: 'latest' | 'all'
  page: number
  pageSize: number
}

type ListRow = {
  document_id: string
  document_group_id: string
  version_no: number
  is_latest: boolean
  title: string
  original_filename: string
  document_type_code: string
  processing_status: string
  uploaded_at: string
  deleted_at?: string | null
}

export const DOCUMENT_PAGE_SIZES = [10, 20, 50]
export const DOCUMENT_STATUS_OPTIONS = [
  { value: 'UPLOADED', label: '처리 대기' },
  { value: 'PROCESSING', label: '처리 중' },
  { value: 'READY', label: '처리 완료' },
  { value: 'FAILED', label: '처리 실패' },
]

export function documentStatusLabel(status: string): string {
  return DOCUMENT_STATUS_OPTIONS.find((option) => option.value === status)?.label ?? status
}

export function createDocumentListFilters(): DocumentListFilters {
  return { keyword: '', type: '', status: '', sort: 'newest', view: 'latest', page: 1, pageSize: 10 }
}

export function changeDocumentFilters(
  current: DocumentListFilters,
  patch: Partial<Pick<DocumentListFilters, 'keyword' | 'type' | 'status' | 'sort' | 'view'>>,
): DocumentListFilters {
  return { ...current, ...patch, page: 1 }
}

export function changeDocumentPage(current: DocumentListFilters, page: number, pageSize: number): DocumentListFilters {
  if (!DOCUMENT_PAGE_SIZES.includes(pageSize) || !Number.isInteger(page) || page < 1) return current
  return { ...current, page: pageSize === current.pageSize ? page : 1, pageSize }
}

export function resetDocumentFilters(current: DocumentListFilters): DocumentListFilters {
  return { ...createDocumentListFilters(), pageSize: current.pageSize }
}

export function getDocumentPage<T extends ListRow>(
  rows: readonly T[],
  filters: DocumentListFilters,
  includeDeleted: boolean,
) {
  const keyword = filters.keyword.trim().normalize('NFC').toLocaleLowerCase('ko-KR')
  const matches = rows.filter((row) =>
    (includeDeleted || !row.deleted_at) &&
    (includeDeleted || filters.view === 'all' || row.is_latest === true) &&
    (!filters.type || row.document_type_code === filters.type) &&
    (!filters.status || row.processing_status === filters.status) &&
    (!keyword || [row.title, row.original_filename].some((value) =>
      value.normalize('NFC').toLocaleLowerCase('ko-KR').includes(keyword))),
  ).sort((a, b) => {
    const aTime = Date.parse(a.uploaded_at)
    const bTime = Date.parse(b.uploaded_at)
    if (Number.isFinite(aTime) && Number.isFinite(bTime) && aTime !== bTime) {
      return filters.sort === 'newest' ? bTime - aTime : aTime - bTime
    }
    if (Number.isFinite(aTime) !== Number.isFinite(bTime)) return Number.isFinite(aTime) ? -1 : 1
    return a.document_id < b.document_id ? -1 : a.document_id > b.document_id ? 1 : 0
  })
  const page = Math.min(Math.max(1, filters.page), Math.max(1, Math.ceil(matches.length / filters.pageSize)))
  return { total: matches.length, page, rows: matches.slice((page - 1) * filters.pageSize, page * filters.pageSize) }
}

export function selectVisibleReadyIds(rows: readonly ListRow[], keys: readonly (string | number | bigint)[]): string[] {
  const selected = new Set(keys.map(String))
  return [...new Set(rows.filter((row) =>
    selected.has(row.document_id) && row.processing_status === 'READY' && !row.deleted_at,
  ).map((row) => row.document_id))]
}

/** Version history uses exact group identity, not title, type or filename. */
export function getDocumentHistory<T extends ListRow>(
  rows: readonly T[],
  groupId: string | null,
  includeDeleted: boolean,
): T[] {
  if (!groupId) return []
  return rows.filter((row) =>
    row.document_group_id === groupId && (includeDeleted || !row.deleted_at),
  ).sort((a, b) => b.version_no - a.version_no ||
    (a.document_id < b.document_id ? -1 : a.document_id > b.document_id ? 1 : 0))
}

export function getDocumentInventory(rows: readonly ListRow[], includeDeleted: boolean) {
  const groupCounts = new Map<string, number>()
  let activeVersions = 0
  let latestVersions = 0
  let deletedVersions = 0
  const activeGroups = new Set<string>()
  for (const row of rows) {
    if (row.deleted_at) {
      if (!includeDeleted) continue
      deletedVersions++
    } else {
      activeVersions++
      activeGroups.add(row.document_group_id)
      if (row.is_latest === true) latestVersions++
    }
    groupCounts.set(row.document_group_id, (groupCounts.get(row.document_group_id) ?? 0) + 1)
  }
  return { groupCounts, activeGroups: activeGroups.size, activeVersions, latestVersions, deletedVersions }
}
