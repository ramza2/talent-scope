/** Run: node --experimental-strip-types scripts/check-document-version-upload.ts */
import assert from 'node:assert/strict'
import { matchesVersionTarget, runDocumentVersionUpload, VersionUploadUncertainError, VersionUploadValidationError } from '../src/api/documentVersionUpload.ts'

const target = { personId: 'p1', documentId: 'd1', groupId: 'g1', typeCode: 'DOC-CAREER', versionNo: 2 }
const row = { person_id: 'p1', document_id: 'd1', document_group_id: 'g1', document_type_code: 'DOC-CAREER', version_no: 2, is_latest: true, deleted_at: null }
const file = new File(['%PDF-1.4'], 'new.pdf')
assert.equal(matchesVersionTarget(target, row), true)
for (const patch of [{person_id:'p2'},{document_id:'d2'},{document_group_id:'g2'},{document_type_code:'DOC-OTHER'},{version_no:3},{is_latest:false},{deleted_at:'2026-12-10'}]) {
  assert.equal(matchesVersionTarget(target, {...row, ...patch}), false)
}

function fixture(options: { duplicate?: boolean; stale?: boolean; invalid?: boolean; failResolve?: boolean; failCancel?: boolean; badResult?: boolean; loseActor?: boolean } = {}) {
  const calls: string[] = []
  let current = true
  let reads = 0
  let payload: unknown
  const deps = {
    async getDocument(id: string) {
      calls.push('get:' + id)
      reads++
      return {data: {...row, is_latest: !(options.stale && reads === 2)}}
    },
    async createSession(id: string) { calls.push('create:' + id); return {data:{id:'s1'}} },
    async uploadFiles(id: string, files: File[]) {
      calls.push('upload:' + id)
      assert.deepEqual(files, [file])
      if (options.loseActor) current = false
      return {data:options.invalid ? [] : [{temp_file_id:'t1',validation_status:options.duplicate ? 'DUPLICATE' : 'VALID'}]}
    },
    async resolveSession(id: string, body: unknown) {
      calls.push('resolve:' + id)
      payload = body
      if (options.failResolve) throw new Error('resolve response failed')
      return {data:{person_id:options.badResult ? 'p2' : 'p1',document_ids:[options.duplicate?'d1':'d3'],profile_version:4,upload_session_id:'s1',reused_document_ids:options.duplicate?['d1']:[]}}
    },
    async cancelSession(id: string) {
      calls.push('cancel:' + id)
      if (options.failCancel) throw new Error('cancel failed')
    },
  }
  return {calls, deps, isCurrent:()=>current, payload:()=>payload}
}

const good = fixture()
const result = await runDocumentVersionUpload(target,file,good.isCurrent,good.deps)
assert.deepEqual(good.calls,['get:d1','create:p1','upload:s1','get:d1','resolve:s1'])
assert.deepEqual(good.payload(),{mode:'LINK_EXISTING',person_id:'p1',document_resolution:[{temp_file_id:'t1',mode:'NEW_VERSION',document_group_id:'g1',document_type_code:'DOC-CAREER'}]})
assert.deepEqual(result.data.document_ids,['d3'])
const duplicate = fixture({duplicate:true})
assert.deepEqual((await runDocumentVersionUpload(target,file,duplicate.isCurrent,duplicate.deps)).data.reused_document_ids,['d1'])
assert.equal(duplicate.calls.filter(c=>c.startsWith('resolve')).length,1)
const stale = fixture({stale:true})
await assert.rejects(runDocumentVersionUpload(target,file,stale.isCurrent,stale.deps),VersionUploadValidationError)
assert.deepEqual(stale.calls,['get:d1','create:p1','upload:s1','get:d1','cancel:s1'])
const invalid = fixture({invalid:true})
await assert.rejects(runDocumentVersionUpload(target,file,invalid.isCurrent,invalid.deps),VersionUploadValidationError)
assert.deepEqual(invalid.calls,['get:d1','create:p1','upload:s1','cancel:s1'])
const failed = fixture({failResolve:true})
await assert.rejects(runDocumentVersionUpload(target,file,failed.isCurrent,failed.deps),/resolve response failed/)
assert.equal(failed.calls.at(-1),'cancel:s1')
assert.equal(failed.calls.filter(c=>c.startsWith('resolve')).length,1)
const uncertain = fixture({failResolve:true,failCancel:true})
await assert.rejects(runDocumentVersionUpload(target,file,uncertain.isCurrent,uncertain.deps),VersionUploadUncertainError)
assert.equal(uncertain.calls.at(-1),'cancel:s1')
const bad = fixture({badResult:true,failCancel:true})
await assert.rejects(runDocumentVersionUpload(target,file,bad.isCurrent,bad.deps),VersionUploadUncertainError)
const lost = fixture({loseActor:true})
await assert.rejects(runDocumentVersionUpload(target,file,lost.isCurrent,lost.deps),VersionUploadUncertainError)
assert.deepEqual(lost.calls,['get:d1','create:p1','upload:s1'])
const empty = fixture()
await assert.rejects(runDocumentVersionUpload(target,new File([],'empty.pdf'),empty.isCurrent,empty.deps),VersionUploadValidationError)
assert.deepEqual(empty.calls,[])
await assert.rejects(runDocumentVersionUpload(target,file,()=>false,empty.deps),VersionUploadValidationError)
assert.deepEqual(empty.calls,[])
console.log('TALENTSCOPE_UX06C1_VERSION_UPLOAD_CHECKS_PASS')
