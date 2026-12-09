import { compareRevisionSnapshots, summarizeRevisionDiff, type Snapshot } from '../src/pages/people/revisionComparison.ts'

let assertions = 0
function assert(condition: unknown, message: string): asserts condition {
  assertions += 1
  if (!condition) throw new Error(message)
}
function snapshot(overrides: Snapshot = {}): Snapshot {
  return {
    profile: { name: 'Synthetic', technical_grade: 'INTERMEDIATE', profile_version: 1, email: null },
    jobs: [], skills: [], expertise: [], employment_history: [],
    projects: [], education: [], certifications: [], ...overrides,
  }
}
function project(overrides: Snapshot = {}): Snapshot {
  return {
    id: 'p1', project_name: 'Synthetic project', customer_name: null,
    jobs: [], skills: [], expertise: [], business_domains: [], customer_types: [],
    ...overrides,
  }
}
const a = snapshot()
const b = snapshot({ profile: { email: null, profile_version: 2, technical_grade: 'INTERMEDIATE', name: 'Synthetic' } })
assert(compareRevisionSnapshots(a, b).changes.length === 0, 'version and object key order ignored')
assert(compareRevisionSnapshots(a, b).warnings.length === 0, 'complete known sections')
const profile = compareRevisionSnapshots(a, snapshot({ profile: { ...a.profile as Snapshot, email: '', technical_grade: 'ADVANCED' } }))
assert(profile.changes.length === 2, 'two profile changes')
assert(profile.changes.some(c => c.field === 'email' && c.before === null && c.after === ''), 'null and empty distinct')
const missing = compareRevisionSnapshots(a, snapshot({ profile: { name: 'Synthetic', technical_grade: 'INTERMEDIATE', profile_version: 2 } }))
assert(missing.changes.length === 0 && missing.warnings.length === 1, 'missing scalar not deletion')
const job1 = { job_code: 'J', job_type: 'PRIMARY', name: 'PL', sort_order: 0 }
const job2 = { job_code: 'J', job_type: 'SECONDARY', name: 'PL', sort_order: 1 }
const reorder = compareRevisionSnapshots(snapshot({ jobs: [job1, job2] }), snapshot({ jobs: [job2, job1] }))
assert(reorder.changes.length === 0 && reorder.warnings.length === 0, 'composite key and array reorder')
const typeChange = summarizeRevisionDiff(compareRevisionSnapshots(snapshot({ jobs: [job1] }), snapshot({ jobs: [job2] })))
assert(typeChange.added === 1 && typeChange.removed === 1, 'job type changes identity')
const orderChange = compareRevisionSnapshots(snapshot({ jobs: [job1] }), snapshot({ jobs: [{ ...job1, sort_order: 2 }] }))
assert(orderChange.changes[0]?.field === 'sort_order', 'explicit sort order change visible')
const skill = (tech_code: string, name: string, is_representative = false) =>
  ({ tech_code, name, is_representative, source_type: 'USER', experience_months: 12 })
const diff = compareRevisionSnapshots(
  snapshot({ skills: [skill('PY', 'Python'), skill('PHP', 'PHP')] }),
  snapshot({ skills: [{ ...skill('PY', 'Python 3', true), source_type: 'AI_CONFIRMED' }, skill('JAVA', 'Java')] }),
)
const counts = summarizeRevisionDiff(diff)
assert(counts.added === 1 && counts.removed === 1 && counts.changed === 1 && counts.metadata === 2, 'business and metadata counts')
assert(diff.changes.some(c => c.field === 'is_representative' && c.after === true && !c.metadata), 'representative changes')
assert(diff.changes.filter(c => c.metadata).every(c => c.field === 'name' || c.field === 'source_type'), 'metadata separation')
const p = project({ skills: [{ code: 'PY', name: 'Python' }], expertise: [{ code: 'EXP', name: 'RAG', evidence_type: 'EXPLICIT' }] })
const q = project({ project_name: 'Renamed', skills: [{ code: 'SQL', name: 'SQL' }, { code: 'PY', name: 'Python' }],
  expertise: [{ code: 'EXP', name: 'RAG', evidence_type: 'INFERRED' }],
  business_domains: [{ code: 'B', name: 'Healthcare' }], customer_types: [{ code: 'C', name: 'Public' }],
  jobs: [{ code: 'J', name: 'PL' }] })
const projects = compareRevisionSnapshots(snapshot({ projects: [p] }), snapshot({ projects: [q] }))
assert(projects.changes.length === 6 && projects.warnings.length === 0, 'project rename and five relation categories')
assert(projects.changes.filter(c => c.kind === 'added').length === 4, 'nested additions')
assert(projects.changes.some(c => c.field === 'evidence_type' && c.kind === 'changed'), 'nested evidence type')
assert(projects.changes.some(c => c.field === 'project_name' && c.kind === 'changed'), 'same ID rename')
const projectAdded = compareRevisionSnapshots(a, snapshot({ projects: [q] }))
assert(projectAdded.changes.length === 1 && projectAdded.changes[0].kind === 'added', 'new project counted once')
const projectRemoved = compareRevisionSnapshots(snapshot({ projects: [q] }), a)
assert(projectRemoved.changes.length === 1 && projectRemoved.changes[0].kind === 'removed', 'removed project counted once')
const nestedOrder = compareRevisionSnapshots(snapshot({ projects: [q] }), snapshot({ projects: [{ ...q, skills: [...q.skills as unknown[]].reverse() }] }))
assert(nestedOrder.changes.length === 0, 'nested relation order ignored')
const malformed = compareRevisionSnapshots(snapshot({ projects: [p, p] }), snapshot({ projects: [] }))
assert(malformed.changes.length === 0 && malformed.warnings.some(w => w.includes('중복')), 'duplicate IDs fail closed')
const missingId = compareRevisionSnapshots(snapshot({ education: [{ school_name: 'School' }] }), a)
assert(missingId.changes.length === 0 && missingId.warnings.length === 1, 'missing identity not deletion')
const partialProject = project()
delete partialProject.customer_types
const partial = compareRevisionSnapshots(snapshot({ projects: [partialProject] }), snapshot({ projects: [q] }))
assert(partial.warnings.some(w => w.includes('고객 유형')) && !partial.changes.some(c => c.label.includes('고객 유형')), 'legacy missing nested collection not addition')
const absent = snapshot()
delete absent.skills
const absentResult = compareRevisionSnapshots(absent, snapshot({ skills: [skill('PY', 'Python')] }))
assert(absentResult.changes.length === 0 && absentResult.warnings.length === 1, 'missing section not empty section')
const unknown = compareRevisionSnapshots(a, snapshot({ future: { x: 1 } }))
assert(unknown.changes.length === 0 && unknown.warnings.length === 1, 'unsupported section warning')
const bad = compareRevisionSnapshots(snapshot({ profile: null, skills: 'bad' }), a)
assert(bad.changes.length === 0 && bad.warnings.length === 2, 'malformed shape handled')
const employment = compareRevisionSnapshots(snapshot({ employment_history: [{ id: 'e', company_name: 'A' }] }), snapshot({ employment_history: [{ id: 'e', company_name: 'B' }] }))
assert(employment.changes[0]?.field === 'company_name', 'employment identity')
const education = compareRevisionSnapshots(a, snapshot({ education: [{ id: 'e', school_name: 'School' }], certifications: [{ id: 'c', certification_name: 'Cert' }] }))
assert(education.changes.length === 2 && education.changes.every(c => c.kind === 'added'), 'education and certification additions')
const expertise = compareRevisionSnapshots(snapshot({ expertise: [{ exp_code: 'E', name: 'RAG', evidence_type: 'EXPLICIT' }] }), snapshot({ expertise: [{ exp_code: 'E', name: 'RAG', evidence_type: 'INFERRED' }] }))
assert(expertise.changes[0]?.field === 'evidence_type' && !expertise.changes[0].metadata, 'person expertise evidence change')
const stable = JSON.stringify([p, q])
compareRevisionSnapshots(snapshot({ projects: [p] }), snapshot({ projects: [q] }))
assert(JSON.stringify([p, q]) === stable, 'input snapshots untouched')
console.log('TALENTSCOPE_UX03_REVISION_COMPARISON_PASS (' + assertions + ' assertions)')
