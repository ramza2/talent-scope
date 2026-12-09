import type { AuthUser } from '@/api/client'
import type { PersonStatus, TechnicalGrade } from '@/api/people'

export type PeopleListOwner = Pick<AuthUser, 'id' | 'role'>
export type PeopleListSort = 'updated_desc' | 'updated_asc' | 'name_asc'
export type PeopleListDraft = {
  q: string
  status: PersonStatus | ''
  grade: TechnicalGrade | ''
  job_codes: string
  tech_codes: string
  exp_codes: string
  affiliation: string
}
export type PeopleListFilters = PeopleListDraft & {
  sort: PeopleListSort
  page: number
  page_size: number
}
export type PeopleListRouteState = {
  version: 1
  ownerUserId: string
  ownerRole: PeopleListOwner['role']
  draft: PeopleListDraft
  applied: PeopleListFilters
  scrollY: number
}

export const PEOPLE_PAGE_SIZES = [10, 20, 50, 100] as const
export const PEOPLE_SORT_OPTIONS: Array<{ value: PeopleListSort; label: string }> = [
  { value: 'updated_desc', label: '최근 갱신순' },
  { value: 'updated_asc', label: '오래된 갱신순' },
  { value: 'name_asc', label: '이름순' },
]
const statuses = new Set<string>(['', 'ACTIVE', 'INACTIVE', 'ARCHIVED', 'DELETED'])
const grades = new Set<string>(['', 'BEGINNER', 'INTERMEDIATE', 'ADVANCED', 'EXPERT', 'UNKNOWN'])

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown> : null
}
function str(value: unknown): string {
  return typeof value === 'string' ? value : ''
}
function validPage(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1 && value <= 2147483647
}
function validSize(value: unknown): value is number {
  return typeof value === 'number' && PEOPLE_PAGE_SIZES.some((size) => size === value)
}
function validSort(value: unknown): value is PeopleListSort {
  return PEOPLE_SORT_OPTIONS.some((option) => option.value === value)
}
export function normalizePeopleScroll(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? Math.min(value, 2147483647) : 0
}
function normalizeDraft(raw: Record<string, unknown>, owner: PeopleListOwner): PeopleListDraft {
  const status = str(raw.status)
  const grade = str(raw.grade)
  return {
    q: str(raw.q),
    status: statuses.has(status) && (status !== 'DELETED' || owner.role === 'ADMIN')
      ? status as PeopleListDraft['status'] : '',
    grade: grades.has(grade) ? grade as PeopleListDraft['grade'] : '',
    job_codes: str(raw.job_codes),
    tech_codes: str(raw.tech_codes),
    exp_codes: str(raw.exp_codes),
    affiliation: str(raw.affiliation),
  }
}
export function createPeopleListState(owner: PeopleListOwner): PeopleListRouteState {
  const draft = normalizeDraft({}, owner)
  return {
    version: 1, ownerUserId: owner.id, ownerRole: owner.role,
    draft, applied: { ...draft, sort: 'updated_desc', page: 1, page_size: 20 }, scrollY: 0,
  }
}
function matchesOwner(raw: Record<string, unknown>, owner: PeopleListOwner): boolean {
  return raw.version === 1 && raw.ownerUserId === owner.id && raw.ownerRole === owner.role
}
export function parsePeopleListState(raw: unknown, owner: PeopleListOwner): PeopleListRouteState {
  const saved = record(record(raw)?.peopleList)
  if (!saved || !matchesOwner(saved, owner)) return createPeopleListState(owner)
  const draft = record(saved.draft)
  const applied = record(saved.applied)
  if (!draft || !applied) return createPeopleListState(owner)
  return {
    version: 1, ownerUserId: owner.id, ownerRole: owner.role,
    draft: normalizeDraft(draft, owner),
    applied: {
      ...normalizeDraft(applied, owner),
      sort: validSort(applied.sort) ? applied.sort : 'updated_desc',
      page: validPage(applied.page) ? applied.page : 1,
      page_size: validSize(applied.page_size) ? applied.page_size : 20,
    },
    scrollY: normalizePeopleScroll(saved.scrollY),
  }
}
export function peopleListOrigin(owner: PeopleListOwner) {
  return { fromPeopleList: { version: 1, ownerUserId: owner.id, ownerRole: owner.role } }
}
export function isPeopleListOrigin(raw: unknown, owner: PeopleListOwner | null | undefined): boolean {
  const origin = record(record(raw)?.fromPeopleList)
  return Boolean(origin && owner && matchesOwner(origin, owner))
}
export function applyPeopleListSearch(state: PeopleListRouteState): PeopleListRouteState {
  return { ...state, applied: { ...state.applied, ...state.draft, page: 1 }, scrollY: 0 }
}
export function changePeopleListSort(state: PeopleListRouteState, sort: PeopleListSort): PeopleListRouteState {
  if (!validSort(sort) || sort === state.applied.sort) return state
  return { ...state, applied: { ...state.applied, sort, page: 1 }, scrollY: 0 }
}
export function changePeopleListPage(state: PeopleListRouteState, page: number, size: number): PeopleListRouteState {
  if (!validPage(page) || !validSize(size)) return state
  const nextPage = size === state.applied.page_size ? page : 1
  if (nextPage === state.applied.page && size === state.applied.page_size) return state
  return { ...state, applied: { ...state.applied, page: nextPage, page_size: size }, scrollY: 0 }
}
export function reconcilePeopleListPage(state: PeopleListRouteState, total: number): PeopleListRouteState {
  if (!Number.isSafeInteger(total) || total < 0) return state
  const page = Math.min(state.applied.page, Math.max(1, Math.ceil(total / state.applied.page_size)))
  return page === state.applied.page ? state : { ...state, applied: { ...state.applied, page } }
}
