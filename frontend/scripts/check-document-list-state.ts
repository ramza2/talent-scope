/** Run: node --experimental-strip-types scripts/check-document-list-state.ts */
import assert from 'node:assert/strict'
import {
  createDocumentListFilters, changeDocumentFilters, changeDocumentPage, resetDocumentFilters,
  getDocumentPage, selectVisibleReadyIds, documentStatusLabel,
} from '../src/pages/people/documentListState.ts'

const initial = createDocumentListFilters()
const row = (id: string, day: number, patch = {}) => ({
  document_id: id, title: '경력기술서', original_filename: 'Resume.PDF',
  document_type_code: 'DOC-CAREER', processing_status: 'READY',
  uploaded_at: `2026-12-${String(day).padStart(2, '0')}T00:00:00Z`,
  deleted_at: null as string | null, ...patch,
})
const rows = Array.from({ length: 25 }, (_, i) => row(`doc-${i + 1}`, i + 1))
const later = changeDocumentPage(initial, 3, 10)
assert.equal(getDocumentPage(rows, initial, false).total, 25)
assert.equal(getDocumentPage(rows, initial, false).rows.length, 10)
assert.equal(getDocumentPage(rows, initial, false).rows[0].document_id, 'doc-25')
assert.equal(getDocumentPage(rows, later, false).rows.length, 5)
assert.equal(getDocumentPage(rows.slice(0, 9), later, false).page, 1)
assert.equal(getDocumentPage([], later, false).page, 1)
assert.equal(changeDocumentFilters(later, { keyword: 'resume' }).page, 1)
assert.equal(getDocumentPage(rows, changeDocumentFilters(initial, { keyword: ' RESUME.pdf ' }), false).total, 25)
assert.equal(getDocumentPage(rows, changeDocumentFilters(initial, { keyword: '경력기술' }), false).total, 25)
assert.equal(getDocumentPage(rows, changeDocumentFilters(initial, { keyword: '없음' }), false).total, 0)
assert.equal(getDocumentPage(rows, changeDocumentFilters(initial, { sort: 'oldest' }), false).rows[0].document_id, 'doc-1')
assert.equal(changeDocumentPage(later, 3, 20).page, 1)
assert.equal(changeDocumentPage(later, 1, 100), later)
assert.equal(changeDocumentPage(later, 0, 10), later)
assert.equal(resetDocumentFilters({ ...later, pageSize: 50, keyword: 'test' }).pageSize, 50)
assert.equal(resetDocumentFilters({ ...later, keyword: 'test' }).keyword, '')
const mixed = [
  row('ready', 1), row('failed', 2, { processing_status: 'FAILED' }),
  row('pending', 3, { processing_status: 'PROCESSING' }),
  row('deleted', 4, { deleted_at: '2026-12-05' }),
  row('other', 5, { document_type_code: 'DOC-RESUME' }),
]
assert.equal(getDocumentPage(mixed, initial, false).total, 4)
assert.equal(getDocumentPage(mixed, initial, true).total, 5)
assert.deepEqual(getDocumentPage(mixed, changeDocumentFilters(initial, { type: 'DOC-RESUME', status: 'READY' }), false).rows.map(r => r.document_id), ['other'])
assert.deepEqual(getDocumentPage(mixed, changeDocumentFilters(initial, { status: 'FAILED' }), false).rows.map(r => r.document_id), ['failed'])
assert.deepEqual(selectVisibleReadyIds(mixed, ['ready', 'deleted', 'failed', 'pending', 'missing', 'ready']), ['ready'])
assert.deepEqual(selectVisibleReadyIds(getDocumentPage(rows, initial, false).rows, ['doc-1', 'doc-25']), ['doc-25'])
assert.deepEqual(selectVisibleReadyIds([], ['ready']), [])
assert.deepEqual(getDocumentPage([row('b', 1), row('a', 1)], initial, false).rows.map(r => r.document_id), ['a', 'b'])
assert.equal(getDocumentPage([row('invalid', 1, { uploaded_at: 'invalid' }), row('valid', 1)], initial, false).rows[0].document_id, 'valid')
assert.equal(documentStatusLabel('READY'), '처리 완료')
assert.equal(documentStatusLabel('FUTURE'), 'FUTURE')
assert.deepEqual(rows.map(r => r.document_id), Array.from({ length: 25 }, (_, i) => `doc-${i + 1}`))
console.log('TALENTSCOPE_UX06B1_DOCUMENT_LIST_STATE_PASS (28 assertions)')
