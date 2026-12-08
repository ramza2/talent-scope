import type { ProjectFilters } from '@/api/projects'

export type ProjectListState = ProjectFilters & { page: number; page_size: number }
export type ProjectFilterPatch = Omit<ProjectFilters, 'page' | 'page_size'>

export function createProjectListState(): ProjectListState {
  return { page: 1, page_size: 10 }
}

export function changeProjectFilters(
  current: ProjectListState,
  patch: ProjectFilterPatch,
): ProjectListState {
  return { ...current, ...patch, page: 1 }
}

export function changeProjectPage(
  current: ProjectListState,
  page: number,
  pageSize: number,
): ProjectListState {
  if (![10, 20, 50].includes(pageSize) || !Number.isInteger(page) || page < 1) return current
  return { ...current, page: pageSize === current.page_size ? page : 1, page_size: pageSize }
}

export function reconcileProjectPage(current: ProjectListState, total: number): ProjectListState {
  const lastPage = Math.max(1, Math.ceil(total / current.page_size))
  return current.page > lastPage ? { ...current, page: lastPage } : current
}

export function hasProjectFilters(current: ProjectListState): boolean {
  return Boolean(
    current.job_codes || current.tech_codes || current.exp_codes ||
    current.biz_codes || current.customer_type_codes || current.from || current.to
  )
}

export function resetProjectFilters(current: ProjectListState): ProjectListState {
  return { page: 1, page_size: current.page_size }
}
