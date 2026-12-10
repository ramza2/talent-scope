/** Run: npx tsx --tsconfig tsconfig.app.json scripts/check-search-project-evidence.ts */
import assert from 'node:assert/strict'
import { createSearchProjectSelection, matchesSelectedProject, selectSearchProjectEvidence } from '../src/pages/search/searchProjectEvidence.ts'

const evidenceIds = ['e2', 'e1', 'e2', '', 'e3']
const selection = createSearchProjectSelection('person-a', 'project-a', evidenceIds, 'evidence')
assert.deepEqual(selection, { personId: 'person-a', projectId: 'project-a', evidenceIds: ['e2', 'e1', 'e3'], initialTab: 'evidence' })
assert.deepEqual(evidenceIds, ['e2', 'e1', 'e2', '', 'e3'])
assert.deepEqual(createSearchProjectSelection('p', 'q', null, 'detail').evidenceIds, [])
assert.equal(createSearchProjectSelection('p', 'q', [], 'detail').initialTab, 'detail')

const e1 = { id: 'e1', document: { id: 'doc-old', version_no: 1 }, page_no: 4 }
const e2 = { id: 'e2', document: { id: 'doc-new', version_no: 2 }, page_no: 7 }
const unrelated = { id: 'other', document: { id: 'doc-other', version_no: 3 }, page_no: 2 }
const duplicate = { ...e2, page_no: 99 }
assert.deepEqual(selectSearchProjectEvidence(selection.evidenceIds, [e1, unrelated, e2, duplicate]), { items: [e2, e1], missingCount: 1 })
assert.deepEqual(selectSearchProjectEvidence(['e2', 'e2', ''], [e2]), { items: [e2], missingCount: 0 })
assert.deepEqual(selectSearchProjectEvidence([], [unrelated]), { items: [], missingCount: 0 })
assert.deepEqual(selectSearchProjectEvidence(['e3'], [unrelated]), { items: [], missingCount: 1 })
assert.deepEqual(selectSearchProjectEvidence(['e1', 'e2'], []), { items: [], missingCount: 2 })
assert.equal(matchesSelectedProject(selection, { id: 'project-a', person_id: 'person-a' }), true)
assert.equal(matchesSelectedProject(selection, { id: 'project-b', person_id: 'person-a' }), false)
assert.equal(matchesSelectedProject(selection, { id: 'project-a', person_id: 'person-b' }), false)
assert.equal(matchesSelectedProject(selection, null), false)
console.log('search project evidence checks: OK (13 assertions)')
