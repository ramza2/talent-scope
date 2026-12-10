/** Run: npx tsx --tsconfig tsconfig.app.json scripts/check-evidence-document-access.ts */
import assert from 'node:assert/strict'
import { createEvidenceDownloadGate, resolveEvidenceDocument } from '../src/pages/search/evidenceDocumentAccess.ts'

const id = '11111111-1111-4111-8111-111111111111'
const other = '22222222-2222-4222-8222-222222222222'
const metadata = { document_id: id, version_no: 2, original_filename: '경력기술서.docx', preview_available: true }
const ready = { kind: 'ready', documentId: id, filename: metadata.original_filename, preview: true, deleted: false }

assert.deepEqual(resolveEvidenceDocument(id, 2, metadata, 'USER'), ready)
assert.deepEqual(resolveEvidenceDocument(id, null, metadata, 'USER'), ready)
assert.deepEqual(resolveEvidenceDocument(id, 1, metadata, 'USER'), { kind: 'mismatch' })
assert.deepEqual(resolveEvidenceDocument(other, 2, metadata, 'ADMIN'), { kind: 'mismatch' })
assert.deepEqual(resolveEvidenceDocument(null, 2, metadata, 'ADMIN'), { kind: 'unavailable' })
assert.deepEqual(resolveEvidenceDocument('', 2, metadata, 'USER'), { kind: 'unavailable' })
assert.deepEqual(resolveEvidenceDocument(id, 2, undefined, 'USER'), { kind: 'unavailable' })
assert.deepEqual(resolveEvidenceDocument(id, 2, { ...metadata, original_filename: '' }, 'ADMIN'), { kind: 'unavailable' })
assert.deepEqual(resolveEvidenceDocument(id, 2, { ...metadata, preview_available: false }, 'USER'), { ...ready, preview: false })
const deleted = { ...metadata, deleted_at: '2026-01-01T00:00:00Z' }
assert.deepEqual(resolveEvidenceDocument(id, 2, deleted, 'USER'), { kind: 'unavailable' })
assert.deepEqual(resolveEvidenceDocument(id, 2, deleted, 'ADMIN'), { ...ready, deleted: true })

const run = createEvidenceDownloadGate()
let release!: () => void
let calls = 0
const first = run(id, async () => {
  calls++
  await new Promise<void>((resolve) => { release = resolve })
})
assert.equal(await run(id, async () => { calls++ }), false)
assert.equal(calls, 1)
assert.equal(await run(other, async () => { calls++ }), true)
release()
assert.equal(await first, true)
assert.equal(await run(id, async () => { calls++ }), true)
assert.equal(calls, 3)
await assert.rejects(run(id, async () => { throw new Error('download failed') }), /download failed/)
assert.equal(await run(id, async () => { calls++ }), true)
assert.equal(calls, 4)
console.log('evidence document access checks: OK (20 assertions)')
