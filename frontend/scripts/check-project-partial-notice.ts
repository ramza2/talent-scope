import assert from 'node:assert/strict'
import { hasPartialProjectAnalysis } from '../src/api/projectPartialNotice.ts'

const marker = {
  reason: 'PROJECT_SHORT_PAGE_LENGTH_EXHAUSTED',
  failed_chunk_count: 1,
  failed_page_chunk_index: 5,
  requires_review: true,
}
const candidate = { project_analysis_partial: marker }
assert.equal(hasPartialProjectAnalysis('REVIEWING', candidate), true)
assert.equal(hasPartialProjectAnalysis('CONFIRMED', candidate), true)

for (const status of ['DEFERRED', 'QUEUED', 'PROCESSING', 'FAILED', 'CANCELLED']) {
  assert.equal(hasPartialProjectAnalysis(status, candidate), false)
}
for (const invalid of [
  null,
  {},
  [],
  { project_analysis_partial: null },
  { project_analysis_partial: [] },
  { project_analysis_partial: { ...marker, reason: 'other' } },
  { project_analysis_partial: { ...marker, failed_chunk_count: 2 } },
  { project_analysis_partial: { ...marker, failed_page_chunk_index: -1 } },
  { project_analysis_partial: { ...marker, failed_page_chunk_index: 1.5 } },
  { project_analysis_partial: { ...marker, failed_page_chunk_index: '5' } },
  { project_analysis_partial: { ...marker, requires_review: false } },
]) {
  assert.equal(hasPartialProjectAnalysis('REVIEWING', invalid), false)
}
assert.equal(hasPartialProjectAnalysis('REVIEWING', {
  project_analysis_partial: { ...marker, failed_page_chunk_index: 0 },
}), true)
console.log('V42C_PROJECT_PARTIAL_NOTICE_19_CASES_PASS')
