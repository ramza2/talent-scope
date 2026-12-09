import {
  changeRevisionPage,
  createRevisionPageState,
  reconcileRevisionPage,
} from '../src/pages/people/revisionPageState.ts'

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message)
}

const initial = createRevisionPageState()
assert(initial.page === 1 && initial.pageSize === 20, 'default page and size')
const second = changeRevisionPage(initial, 2, 20)
assert(second.page === 2 && second.pageSize === 20, '21st revision reachable')
assert(changeRevisionPage(second, 3, 20).page === 3, 'next page')
assert(changeRevisionPage(second, 1, 20).page === 1, 'previous page')
for (const size of [10, 50]) {
  const changed = changeRevisionPage(second, 2, size)
  assert(changed.page === 1 && changed.pageSize === size, 'size change resets page')
}
assert(changeRevisionPage(second, 2, 20) === second, 'no-op stable')
assert(changeRevisionPage(second, 0, 20) === second, 'invalid page rejected')
assert(changeRevisionPage(second, 1.5, 20) === second, 'fractional page rejected')
assert(changeRevisionPage(second, 1, 100) === second, 'unsupported size rejected')
assert(reconcileRevisionPage(second, 21) === second, 'valid last page unchanged')
assert(reconcileRevisionPage(second, 20).page === 1, 'out of range clamped')
assert(reconcileRevisionPage(second, 0).page === 1, 'zero rows clamped')
assert(reconcileRevisionPage(second, 20).pageSize === 20, 'clamp preserves size')
assert(createRevisionPageState().page === 1 && createRevisionPageState().pageSize === 20, 'new person starts fresh')
console.log('TALENTSCOPE_UX02_REVISION_PAGE_STATE_PASS (15 assertions)')
