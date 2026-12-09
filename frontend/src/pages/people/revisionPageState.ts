export type RevisionPageState = { page: number; pageSize: number }

export function createRevisionPageState(): RevisionPageState {
  return { page: 1, pageSize: 20 }
}

export function changeRevisionPage(
  current: RevisionPageState,
  page: number,
  pageSize: number,
): RevisionPageState {
  if (![10, 20, 50].includes(pageSize) || !Number.isInteger(page) || page < 1) return current
  const nextPage = pageSize === current.pageSize ? page : 1
  if (nextPage === current.page && pageSize === current.pageSize) return current
  return { page: nextPage, pageSize }
}

export function reconcileRevisionPage(current: RevisionPageState, total: number): RevisionPageState {
  const lastPage = Math.max(1, Math.ceil(total / current.pageSize))
  return current.page > lastPage ? { ...current, page: lastPage } : current
}
