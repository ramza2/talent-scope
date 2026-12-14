/** Run: node --experimental-strip-types scripts/check-document-upload-feedback.ts */
import assert from 'node:assert/strict'
import {
  DOCUMENT_UPLOAD_ACCEPT, documentFileIssue, uploadProgressLabel,
  summarizeRegistration, countDocumentProcessing, DocumentUploadUncertainError,
} from '../src/api/documentUploadFeedback.ts'

assert.equal(documentFileIssue({name:'resume.PDF',size:1}),null)
assert.equal(documentFileIssue({name:'경력.hwpx',size:5}),null)
assert.equal(documentFileIssue({name:'archive.xlsx',size:10}),null)
assert.equal(documentFileIssue({name:'resume.pdf.exe',size:1}),'지원하지 않는 파일 형식입니다.')
assert.equal(documentFileIssue({name:'pdf',size:1}),'지원하지 않는 파일 형식입니다.')
assert.equal(documentFileIssue({name:'empty.pdf',size:0}),'빈 파일은 등록할 수 없습니다.')
assert.equal(documentFileIssue(undefined),'파일 정보를 확인할 수 없습니다.')
assert.equal(DOCUMENT_UPLOAD_ACCEPT.split(',').length,12)
assert.equal(uploadProgressLabel({stage:'types',completed:2,total:3}),'문서 종류 저장 중 (2/3)')
assert.equal(uploadProgressLabel({stage:'resolve'}),'문서 등록 확정 중')
const data = {person_id:'p1',upload_session_id:'s1',document_ids:['a','b'],reused_document_ids:['b']}
assert.deepEqual(summarizeRegistration(data,'p1','s1',2),{documentIds:['a','b'],newCount:1,reusedCount:1})
assert.equal(summarizeRegistration({...data,reused_document_ids:['a','b']},'p1','s1',2).newCount,0)
assert.equal(summarizeRegistration({...data,reused_document_ids:undefined},'p1','s1',2).newCount,2)
for (const patch of [{person_id:'p2'},{upload_session_id:'s2'},{document_ids:['a']},{document_ids:['a','a']},{reused_document_ids:['x']},{reused_document_ids:['b','b']}]) {
  assert.throws(()=>summarizeRegistration({...data,...patch},'p1','s1',2),DocumentUploadUncertainError)
}
const rows = [
  {document_id:'a',processing_status:'UPLOADED'},
  {document_id:'b',processing_status:'READY'},
  {document_id:'c',processing_status:'PROCESSING'},
  {document_id:'d',processing_status:'FAILED'},
  {document_id:'e',processing_status:'OTHER'},
  {document_id:'f',processing_status:'READY',deleted_at:'2026-12-10'},
  {document_id:'b',processing_status:'READY'},
]
assert.deepEqual(countDocumentProcessing(rows),{uploaded:1,processing:1,ready:1,failed:1,other:1,unavailable:0})
assert.deepEqual(countDocumentProcessing(rows,['a','b','f','missing','b']),{uploaded:1,processing:0,ready:1,failed:0,other:0,unavailable:2})
assert.deepEqual(countDocumentProcessing(rows,[]),{uploaded:0,processing:0,ready:0,failed:0,other:0,unavailable:0})
assert.equal(countDocumentProcessing([],['a']).unavailable,1)
console.log('TALENTSCOPE_UX06C2_UPLOAD_FEEDBACK_PASS (23 assertions)')
