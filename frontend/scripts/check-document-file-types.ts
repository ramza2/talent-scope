/** Run: node --experimental-strip-types scripts/check-document-file-types.ts */
import assert from 'node:assert/strict'
import {
  suggestDocTypeFromFilename, mergeFileDocTypeState, retainManualFileDocTypes, setManualFileDocType,
} from '../src/pages/people/documentFileTypes.ts'

assert.equal(suggestDocTypeFromFilename('이력서.pdf'), 'DOC-RESUME')
assert.equal(suggestDocTypeFromFilename('Resume.PDF'), 'DOC-RESUME')
assert.equal(suggestDocTypeFromFilename('경력기술서.docx'), 'DOC-CAREER')
assert.equal(suggestDocTypeFromFilename('프로필.pptx'), 'DOC-PROFILE')
assert.equal(suggestDocTypeFromFilename('자격증.pdf'), 'DOC-CERT')
assert.equal(suggestDocTypeFromFilename('KOSA.pdf'), 'DOC-KOSA')
assert.equal(suggestDocTypeFromFilename('Portfolio.pdf'), 'DOC-PORTFOLIO')
assert.equal(suggestDocTypeFromFilename('졸업증명.pdf'), 'DOC-EDU')
assert.equal(suggestDocTypeFromFilename('unknown.pdf'), undefined)

const files = [
  { uid: 'a', name: '이력서.pdf' },
  { uid: 'b', name: '이력서.pdf' },
  { uid: 'c', name: '', originFileObj: { name: '프로필.pptx' } },
  { uid: 'd', name: 'unknown.pdf' },
]
const active = new Set(['DOC-RESUME', 'DOC-CAREER', 'DOC-PROFILE'])
const noCodes = new Set<string>()
assert.equal(mergeFileDocTypeState(files, {}, noCodes).a.source, null)
assert.equal(mergeFileDocTypeState(files, {}, active).a.documentTypeCode, 'DOC-RESUME')
assert.equal(mergeFileDocTypeState(files, {}, active).c.documentTypeCode, 'DOC-PROFILE')
assert.equal(mergeFileDocTypeState(files, {}, active).d.source, null)

const initial = setManualFileDocType({}, 'a', 'DOC-CAREER')
const manual = setManualFileDocType(initial, 'b', undefined)
assert.equal(initial.b, undefined)
assert.equal(manual.a.documentTypeCode, 'DOC-CAREER')
assert.equal(manual.b.source, 'manual')
const derived = mergeFileDocTypeState(files, manual, active)
assert.equal(derived.a.documentTypeCode, 'DOC-CAREER')
assert.equal(derived.b.documentTypeCode, undefined)
assert.equal(derived.b.source, 'manual')
assert.equal(derived.c.source, 'suggested')
assert.equal(mergeFileDocTypeState(files, manual, noCodes).a.documentTypeCode, 'DOC-CAREER')
assert.equal(mergeFileDocTypeState(files, manual, new Set(['DOC-RESUME'])).c.documentTypeCode, undefined)
assert.equal(active.has(derived.a.documentTypeCode ?? ''), true)
assert.equal(new Set(['DOC-RESUME']).has(derived.a.documentTypeCode ?? ''), false)

const retained = retainManualFileDocTypes(files.slice(1), manual)
assert.equal(retained.a, undefined)
assert.equal(retained.b.source, 'manual')
assert.equal(retainManualFileDocTypes(files, derived).c, undefined)
assert.deepEqual(Object.keys(retainManualFileDocTypes([], manual)), [])
assert.equal(mergeFileDocTypeState(files, retained, active).a.documentTypeCode, 'DOC-RESUME')
assert.equal(mergeFileDocTypeState([...files].reverse(), manual, active).a.documentTypeCode, 'DOC-CAREER')
assert.equal(mergeFileDocTypeState(files, {}, active).b.source, 'suggested')
assert.equal(mergeFileDocTypeState([{uid:'__proto__', name:'이력서.pdf'}], {}, active)['__proto__'].documentTypeCode, 'DOC-RESUME')
console.log('TALENTSCOPE_UX06D_FILE_TYPE_STATE_PASS (32 assertions)')
