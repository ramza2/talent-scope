/** Run: node --experimental-strip-types scripts/check-document-upload-api.ts
 * Executes the actual API module with fetch replaced; never contacts a server.
 */
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { existsSync } from 'node:fs'

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith('@/')) {
      return nextResolve(new URL('../src/' + specifier.slice(2) + '.ts', import.meta.url).href, context)
    }
    if (specifier.startsWith('.') && context.parentURL?.startsWith('file:')) {
      const url = new URL(specifier + '.ts', context.parentURL)
      if (existsSync(url)) return nextResolve(url.href, context)
    }
    return nextResolve(specifier, context)
  },
})
Object.defineProperty(globalThis, 'document', { value: { cookie: 'ts_csrf=synthetic-test' }, configurable: true })
const { promoteExistingPersonDocuments, promoteDocumentVersion } = await import('../src/api/documents.ts')
const { DocumentUploadUncertainError, DocumentUploadInputError } = await import('../src/api/documentUploadFeedback.ts')

const file = new File(['%PDF-1.4 sample'], 'test.pdf')
const item = { file, documentTypeCode: 'DOC-CAREER' }
const target = {personId:'p1',documentId:'d1',groupId:'g1',typeCode:'DOC-CAREER',versionNo:2}
const targetRow = {person_id:'p1',document_id:'d1',document_group_id:'g1',document_type_code:'DOC-CAREER',version_no:2,is_latest:true,deleted_at:null}

function fixture(options: { failResolve?: boolean; failCancel?: boolean; invalidUpload?: boolean; badResult?: boolean; loseActor?: boolean } = {}) {
  const calls: string[] = []
  const stages: string[] = []
  let current = true
  let payload: unknown
  const reply = (data: unknown, status = 200) => new Response(JSON.stringify(data), {status})
  globalThis.fetch = async (input, init) => {
    const path = String(input)
    const method = init?.method ?? 'GET'
    calls.push(method + ' ' + path)
    if (path === '/api/v1/documents/d1' && method === 'GET') return reply({data:targetRow})
    if (path === '/api/v1/upload-sessions' && method === 'POST') {
      assert.deepEqual(JSON.parse(String(init?.body)),{target_person_id:'p1'})
      return reply({data:{id:'s1'}})
    }
    if (path === '/api/v1/upload-sessions/s1/files' && method === 'POST') {
      assert.ok(init?.body instanceof FormData)
      assert.equal(init.body.getAll('files').length,1)
      if (options.loseActor) current = false
      return reply({data:options.invalidUpload?[]:[{temp_file_id:'t1',original_filename:'test.pdf',validation_status:'VALID'}]})
    }
    if (path === '/api/v1/upload-sessions/s1/files/t1' && method === 'PATCH') {
      assert.deepEqual(JSON.parse(String(init?.body)),{document_type_code:'DOC-CAREER'})
      return reply({data:[]})
    }
    if (path === '/api/v1/upload-sessions/s1/resolve' && method === 'POST') {
      payload = JSON.parse(String(init?.body))
      if (options.failResolve) throw new Error('synthetic resolve failure')
      return reply({data:{person_id:options.badResult?'other':'p1',upload_session_id:'s1',profile_version:1,document_ids:['d2'],reused_document_ids:[]}})
    }
    if (path === '/api/v1/upload-sessions/s1' && method === 'DELETE') {
      if (options.failCancel) return reply({detail:'synthetic cancel failure'},409)
      return new Response(null,{status:204})
    }
    throw new Error('Unexpected mocked request: ' + method + ' ' + path)
  }
  const progress = (value: {stage:string}) => stages.push(value.stage)
  return {calls,stages,progress,isCurrent:()=>current,payload:()=>payload}
}
const group = fixture()
const result = await promoteExistingPersonDocuments({personId:'p1',items:[item],mode:'NEW_GROUP',isCurrent:group.isCurrent,onProgress:group.progress})
assert.deepEqual(group.stages,['session','files','types','resolve'])
assert.deepEqual(result.registrationSummary,{documentIds:['d2'],newCount:1,reusedCount:0})
assert.deepEqual(group.payload(),{mode:'LINK_EXISTING',person_id:'p1',document_resolution:[{temp_file_id:'t1',mode:'NEW_GROUP',document_type_code:'DOC-CAREER',title:'test.pdf'}]})
assert.equal(group.calls.length,4)
const failed = fixture({failResolve:true})
await assert.rejects(promoteExistingPersonDocuments({personId:'p1',items:[item],isCurrent:failed.isCurrent,onProgress:failed.progress}),/synthetic resolve failure/)
assert.equal(failed.calls.at(-1),'DELETE /api/v1/upload-sessions/s1')
assert.equal(failed.stages.at(-1),'cleanup')
assert.equal(failed.calls.filter(c=>c.endsWith('/resolve')).length,1)
const uncertain = fixture({failResolve:true,failCancel:true})
await assert.rejects(promoteExistingPersonDocuments({personId:'p1',items:[item]}),DocumentUploadUncertainError)
const invalid = fixture({invalidUpload:true})
await assert.rejects(promoteExistingPersonDocuments({personId:'p1',items:[item]}),DocumentUploadInputError)
assert.equal(invalid.calls.at(-1),'DELETE /api/v1/upload-sessions/s1')
assert.ok(!invalid.calls.some(c=>c.endsWith('/resolve')))
const lost = fixture({loseActor:true})
await assert.rejects(promoteExistingPersonDocuments({personId:'p1',items:[item],isCurrent:lost.isCurrent}),DocumentUploadUncertainError)
assert.equal(lost.calls.length,2)
const bad = fixture({badResult:true,failCancel:true})
await assert.rejects(promoteExistingPersonDocuments({personId:'p1',items:[item]}),DocumentUploadUncertainError)
const empty = fixture()
await assert.rejects(promoteExistingPersonDocuments({personId:'p1',items:[]}),DocumentUploadInputError)
assert.equal(empty.calls.length,0)
const version = fixture()
const appended = await promoteDocumentVersion(target,file,version.isCurrent,version.progress)
assert.deepEqual(version.stages,['target','session','files','target','resolve'])
assert.deepEqual(version.payload(),{mode:'LINK_EXISTING',person_id:'p1',document_resolution:[{temp_file_id:'t1',mode:'NEW_VERSION',document_group_id:'g1',document_type_code:'DOC-CAREER'}]})
assert.deepEqual(appended.registrationSummary,{documentIds:['d2'],newCount:1,reusedCount:0})
assert.equal(version.calls.filter(c=>c.startsWith('PATCH')).length,0)
console.log('TALENTSCOPE_UX06C2_MOCK_API_FLOW_PASS')
