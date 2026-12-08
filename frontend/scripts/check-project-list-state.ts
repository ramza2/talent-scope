/** Run with the existing frontend TS runner (no browser or backend needed). */
import {
  createProjectListState,
  changeProjectFilters,
  changeProjectPage,
  reconcileProjectPage,
  hasProjectFilters,
  resetProjectFilters,
} from '../src/pages/people/projectListState'

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message)
}

const initial = createProjectListState()
assert(initial.page === 1 && initial.page_size === 10, 'initial page')
assert(!hasProjectFilters(initial), 'initial filters')
const later = changeProjectPage(initial, 6, 10)
assert(later.page === 6, '51st project is reachable')
const filtered = changeProjectFilters(later, { job_codes: 'JOB-A,JOB-B', tech_codes: 'TECH-A', exp_codes: 'EXP-A', biz_codes: 'BIZ-A', customer_type_codes: 'CUSTOMER-A', from: '2020-01', to: '2025-12' })
assert(filtered.page === 1 && hasProjectFilters(filtered), 'filter resets page')
assert(filtered.job_codes === 'JOB-A,JOB-B' && filtered.tech_codes === 'TECH-A', 'multiple exact codes')
assert(filtered.from === '2020-01' && filtered.to === '2025-12', 'month range preserved')
const page2 = changeProjectPage(filtered, 2, 10)
assert(page2.page === 2 && page2.exp_codes === 'EXP-A' && page2.biz_codes === 'BIZ-A' && page2.customer_type_codes === 'CUSTOMER-A', 'paging preserves all filters')
const resized = changeProjectPage(page2, 2, 50)
assert(resized.page === 1 && resized.page_size === 50 && hasProjectFilters(resized), 'resize resets page')
const cleared = resetProjectFilters(resized)
assert(cleared.page === 1 && cleared.page_size === 50 && !hasProjectFilters(cleared), 'clear preserves page size')
assert(reconcileProjectPage(later, 51) === later, 'last page remains')
assert(reconcileProjectPage(later, 50).page === 5, 'delete last row clamps page')
assert(reconcileProjectPage(later, 0).page === 1, 'empty result clamps page')
assert(reconcileProjectPage(page2, 5).tech_codes === 'TECH-A', 'clamp preserves filter')
assert(changeProjectPage(initial, 2, 100) === initial, 'unsupported page size')
assert(changeProjectPage(initial, 0, 10) === initial, 'invalid page')
assert(changeProjectFilters(filtered, { tech_codes: undefined }).job_codes === 'JOB-A,JOB-B', 'clearing one filter preserves others')
console.log('TALENTSCOPE_UX01_PROJECT_LIST_STATE_PASS')
