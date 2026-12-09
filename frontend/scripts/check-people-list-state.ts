import assert from 'node:assert/strict'
import {
  applyPeopleListSearch, changePeopleListPage, changePeopleListSort,
  createPeopleListState, isPeopleListOrigin, normalizePeopleScroll,
  parsePeopleListState, peopleListOrigin, reconcilePeopleListPage,
} from '../src/pages/people/peopleListState.ts'

const admin = { id: 'admin-a', role: 'ADMIN' } as const
const user = { id: 'user-b', role: 'USER' } as const
const initial = createPeopleListState(admin)
assert.deepEqual(initial.applied, { q: '', status: '', grade: '', job_codes: '', tech_codes: '', exp_codes: '', affiliation: '', sort: 'updated_desc', page: 1, page_size: 20 })
const draft = { q: '가상 이름', status: 'DELETED', grade: 'EXPERT', job_codes: 'JOB-1', tech_codes: 'TECH-1', exp_codes: 'EXP-1', affiliation: '가상 소속' } as const
const applied = { ...draft, q: '적용 조건', sort: 'name_asc', page: 3, page_size: 50 } as const
const saved = { ...initial, draft, applied, scrollY: 712.5 }
const route = { peopleList: saved }
assert.deepEqual(parsePeopleListState(route, admin), saved)
assert.deepEqual(parsePeopleListState(route, user), createPeopleListState(user))
assert.deepEqual(parsePeopleListState(route, { ...admin, role: 'USER' }), createPeopleListState({ ...admin, role: 'USER' }))
assert.deepEqual(parsePeopleListState({ peopleList: { ...saved, version: 2 } }, admin), initial)
assert.deepEqual(parsePeopleListState({ peopleList: { ...saved, draft: [] } }, admin), initial)
assert.deepEqual(parsePeopleListState(null, admin), initial)
const malformed = parsePeopleListState({ peopleList: { ...saved, applied: { ...applied, page: -1, page_size: 999, sort: 'bad', grade: 'bad', q: 42 }, scrollY: -1 } }, admin)
assert.deepEqual(malformed.applied, { ...applied, page: 1, page_size: 20, sort: 'updated_desc', grade: '', q: '' })
assert.equal(malformed.scrollY, 0)
const forbidden = parsePeopleListState({ peopleList: { ...saved, ownerUserId: user.id, ownerRole: user.role } }, user)
assert.equal(forbidden.draft.status, '')
assert.equal(forbidden.applied.status, '')
const searched = applyPeopleListSearch(saved)
assert.deepEqual(searched.applied, { ...draft, sort: 'name_asc', page: 1, page_size: 50 })
assert.equal(searched.scrollY, 0)
const sorted = changePeopleListSort(saved, 'updated_asc')
assert.deepEqual(sorted.applied, { ...applied, sort: 'updated_asc', page: 1 })
assert.equal(sorted.draft, draft)
assert.equal(changePeopleListSort(saved, 'name_asc'), saved)
assert.deepEqual(changePeopleListPage(saved, 4, 50).applied, { ...applied, page: 4 })
assert.deepEqual(changePeopleListPage(saved, 2, 100).applied, { ...applied, page: 1, page_size: 100 })
assert.equal(changePeopleListPage(saved, 0, 50), saved)
assert.equal(changePeopleListPage(saved, 1.5, 50), saved)
assert.equal(changePeopleListPage(saved, 1, 999), saved)
assert.equal(changePeopleListPage(saved, 3, 50), saved)
assert.equal(reconcilePeopleListPage(saved, 101), saved)
assert.deepEqual(reconcilePeopleListPage(saved, 100).applied, { ...applied, page: 2 })
assert.equal(reconcilePeopleListPage(saved, 0).applied.page, 1)
assert.equal(reconcilePeopleListPage(saved, -1), saved)
assert.equal(reconcilePeopleListPage(saved, Number.NaN), saved)
assert.equal(reconcilePeopleListPage(saved, 100).scrollY, saved.scrollY)
assert.equal(isPeopleListOrigin(peopleListOrigin(admin), admin), true)
assert.equal(isPeopleListOrigin(peopleListOrigin(admin), user), false)
assert.equal(isPeopleListOrigin(peopleListOrigin(admin), { ...admin, role: 'USER' }), false)
assert.equal(isPeopleListOrigin({ fromSearch: true }, admin), false)
assert.equal(isPeopleListOrigin(null, admin), false)
assert.equal(isPeopleListOrigin(peopleListOrigin(admin), null), false)
assert.equal(normalizePeopleScroll(Infinity), 0)
assert.equal(normalizePeopleScroll(712.5), 712.5)
assert.deepEqual(createPeopleListState(admin), initial)
console.log('TALENTSCOPE_UX04_PEOPLE_LIST_STATE_PASS (37 assertions)')
