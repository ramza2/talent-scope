/** Run: node --experimental-strip-types scripts/check-document-list-state.ts */
import assert from 'node:assert/strict'
import {
  createDocumentListFilters, changeDocumentFilters, changeDocumentPage, resetDocumentFilters,
  getDocumentPage, selectVisibleReadyIds, documentStatusLabel, getDocumentHistory, getDocumentInventory,
} from '../src/pages/people/documentListState.ts'

const initial = createDocumentListFilters()
const row = (id: string, day: number, patch = {}) => ({
  document_id: id, document_group_id: id, version_no: 1, is_latest: true, title: '경력기술서', original_filename: 'Resume.PDF',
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

const versions = [
  row('a-v1', 1, { document_group_id: 'a', version_no: 1, is_latest: false }),
  row('b-v1', 2, { document_group_id: 'b', version_no: 1, is_latest: true }),
  row('a-v2', 3, { document_group_id: 'a', version_no: 2, is_latest: true, processing_status: 'PROCESSING' }),
  row('a-v3-deleted', 4, { document_group_id: 'a', version_no: 3, is_latest: false, deleted_at: '2026-12-05' }),
  row('c-v1', 5, { document_group_id: 'c', version_no: 1, is_latest: true, processing_status: 'FAILED' }),
  row('d-v1-deleted', 6, { document_group_id: 'd', version_no: 1, is_latest: false, deleted_at: '2026-12-07' }),
]
assert.equal(initial.view, 'latest')
assert.deepEqual(getDocumentPage(versions, initial, false).rows.map(r => r.document_id), ['c-v1', 'a-v2', 'b-v1'])
assert.deepEqual(getDocumentPage(versions, { ...initial, status: 'READY' }, false).rows.map(r => r.document_id), ['b-v1'])
assert.deepEqual(getDocumentPage(versions, { ...initial, view: 'all', status: 'READY' }, false).rows.map(r => r.document_id), ['b-v1', 'a-v1'])
assert.equal(getDocumentPage(versions, { ...initial, view: 'all' }, false).total, 4)
assert.equal(getDocumentPage(versions, initial, true).total, 6)
assert.deepEqual(getDocumentHistory(versions, 'a', false).map(r => r.document_id), ['a-v2', 'a-v1'])
assert.deepEqual(getDocumentHistory(versions, 'a', true).map(r => r.document_id), ['a-v3-deleted', 'a-v2', 'a-v1'])
assert.deepEqual(getDocumentHistory(versions, 'b', true).map(r => r.document_id), ['b-v1'])
assert.deepEqual(getDocumentHistory(versions, 'd', false), [])
assert.deepEqual(getDocumentHistory(versions, null, true), [])
assert.deepEqual(getDocumentHistory(versions, 'missing', true), [])
assert.equal(getDocumentInventory(versions, false).activeGroups, 3)
assert.equal(getDocumentInventory(versions, false).activeVersions, 4)
assert.equal(getDocumentInventory(versions, false).latestVersions, 3)
assert.equal(getDocumentInventory(versions, false).deletedVersions, 0)
assert.equal(getDocumentInventory(versions, false).groupCounts.get('a'), 2)
assert.equal(getDocumentInventory(versions, true).deletedVersions, 2)
assert.equal(getDocumentInventory(versions, true).groupCounts.get('a'), 3)
assert.equal(getDocumentInventory(versions, true).groupCounts.get('d'), 1)
assert.equal(changeDocumentFilters({ ...initial, page: 3 }, { view: 'all' }).page, 1)
assert.equal(resetDocumentFilters({ ...initial, view: 'all' }).view, 'latest')
assert.deepEqual(selectVisibleReadyIds(getDocumentPage(versions, initial, false).rows, ['a-v1','a-v2','b-v1']), ['b-v1'])
assert.deepEqual(selectVisibleReadyIds(getDocumentPage(versions, { ...initial, view: 'all' }, false).rows, ['a-v1','a-v2','b-v1']), ['b-v1','a-v1'])
assert.deepEqual(versions.map(r => r.document_id), ['a-v1','b-v1','a-v2','a-v3-deleted','c-v1','d-v1-deleted'])
console.log('TALENTSCOPE_UX06B2_DOCUMENT_VERSION_VIEW_PASS (25 assertions)')
