/** Compare stored snapshots without consulting current profile or taxonomy data. */
export type Snapshot = Record<string, unknown>
export type ChangeKind = 'added' | 'changed' | 'removed'
export type RevisionChange = {
  section: string
  label: string
  field?: string
  kind: ChangeKind
  before: unknown
  after: unknown
  metadata: boolean
}
export type RevisionDiff = {
  changes: RevisionChange[]
  warnings: string[]
}

export const SNAPSHOT_SECTIONS = [
  ['profile', '기본 프로필'],
  ['jobs', '직무'],
  ['skills', '보유 기술'],
  ['expertise', '전문분야'],
  ['employment_history', '근무경력'],
  ['projects', '프로젝트 경력'],
  ['education', '학력'],
  ['certifications', '자격증'],
] as const

export const FIELD_LABELS: Record<string, string> = {
  name: '명칭', birth_year: '출생연도', phone: '연락처', email: '이메일',
  address_region: '거주지역', affiliation_company: '소속회사',
  department: '부서', current_title: '직위', employment_type: '고용형태',
  technical_grade: '기술등급', career_start_date: '경력 시작일',
  career_calculated_months: '계산 경력', career_document_value: '문서상 경력',
  career_confirmed_months: '확정 경력', profile_summary: '프로필 요약',
  job_code: '직무 코드', tech_code: '기술 코드', exp_code: '전문분야 코드',
  code: '코드', job_type: '직무 유형', sort_order: '정렬 순서',
  last_used_year: '최근 사용 연도', experience_months: '경험 기간',
  is_representative: '대표 기술', evidence_type: '근거 유형', source_type: '기록 출처',
  company_name: '회사명', title: '직위', start_date: '시작일', end_date: '종료일',
  responsibilities: '담당 업무', project_name: '프로젝트명', customer_name: '고객사',
  duration_months: '수행 기간', project_summary: '프로젝트 요약',
  school_name: '학교명', major: '전공', degree: '학위', status: '상태',
  certification_name: '자격증명', issuer: '발급기관',
  acquired_date: '취득일', expiry_date: '만료일',
  jobs: '직무', skills: '기술', expertise: '전문분야',
  business_domains: '사업 도메인', customer_types: '고객 유형',
  profile_version: '프로필 버전',
}

const COLLECTIONS = [
  { key: 'jobs', ids: ['job_code', 'job_type'], label: 'name', coded: true },
  { key: 'skills', ids: ['tech_code'], label: 'name', coded: true },
  { key: 'expertise', ids: ['exp_code'], label: 'name', coded: true },
  { key: 'employment_history', ids: ['id'], label: 'company_name', coded: false },
  { key: 'projects', ids: ['id'], label: 'project_name', coded: false },
  { key: 'education', ids: ['id'], label: 'school_name', coded: false },
  { key: 'certifications', ids: ['id'], label: 'certification_name', coded: false },
] as const
const PROJECT_RELATIONS = ['jobs', 'skills', 'expertise', 'business_domains', 'customer_types'] as const

function object(value: unknown): value is Snapshot {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function own(value: Snapshot, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(value, key)
}

// JSON object key order is immaterial. Unknown arrays are not guessed to be sets.
function equal(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v, i) => equal(v, b[i]))
  }
  if (object(a) && object(b)) {
    const keys = Object.keys(a)
    return keys.length === Object.keys(b).length && keys.every(k => own(b, k) && equal(a[k], b[k]))
  }
  return false
}

function identity(row: Snapshot, keys: readonly string[]): string | null {
  const values = keys.map(k => own(row, k) ? row[k] : undefined)
  return values.every(v => typeof v === 'string' && v.trim().length > 0)
    ? JSON.stringify(values) : null
}

function indexRows(value: unknown, ids: readonly string[]): Map<string, Snapshot> | null {
  if (!Array.isArray(value)) return null
  const result = new Map<string, Snapshot>()
  for (const row of value) {
    if (!object(row)) return null
    const key = identity(row, ids)
    if (key === null || result.has(key)) return null
    result.set(key, row)
  }
  return result
}

export function fieldLabel(field: string, section?: string): string {
  if (field === 'name' && section === 'profile') return '성명'
  return Object.prototype.hasOwnProperty.call(FIELD_LABELS, field) ? FIELD_LABELS[field] : field
}

function rowLabel(row: Snapshot, labelKey: string, ids: readonly string[]): string {
  const label = row[labelKey]
  const code = ids.filter(k => k !== 'id').map(k => String(row[k])).join(' / ')
  if (typeof label === 'string' && label.trim()) {
    return code && code !== label ? label + ' (' + code + ')' : label
  }
  return code || String(row.id ?? '식별 불가')
}

export function compareRevisionSnapshots(before: Snapshot, after: Snapshot): RevisionDiff {
  const changes: RevisionChange[] = []
  const warnings: string[] = []

  function compareFields(section: string, label: string, old: Snapshot, next: Snapshot,
    excluded: readonly string[], coded = false) {
    for (const field of Array.from(new Set([...Object.keys(old), ...Object.keys(next)])).sort()) {
      if (excluded.includes(field)) continue
      if (!own(old, field) || !own(next, field)) {
        warnings.push(label + ' · ' + fieldLabel(field, section) + ': 한쪽 Snapshot에 기록 없음')
        continue
      }
      if (!equal(old[field], next[field])) {
        changes.push({
          section, label, field, kind: 'changed', before: old[field], after: next[field],
          metadata: field === 'source_type' || (coded && field === 'name'),
        })
      }
    }
  }

  function compareRows(section: string, label: string, oldValue: unknown, newValue: unknown,
    ids: readonly string[], labelKey: string, coded: boolean, projects = false) {
    const old = indexRows(oldValue, ids)
    const next = indexRows(newValue, ids)
    if (!old || !next) {
      warnings.push(label + ': 목록 누락 또는 유효하지 않은/중복 식별자 — 이 목록은 비교하지 않음')
      return
    }
    for (const key of Array.from(new Set([...old.keys(), ...next.keys()])).sort()) {
      const a = old.get(key)
      const b = next.get(key)
      const row = b ?? a
      if (!row) continue
      const title = (label ? label + ' · ' : '') + rowLabel(row, labelKey, ids)
      if (!a || !b) {
        changes.push({
          section, label: title, kind: a ? 'removed' : 'added',
          before: a, after: b, metadata: false,
        })
        continue
      }
      compareFields(section, title, a, b, projects ? [...ids, ...PROJECT_RELATIONS] : ids, coded)
      if (projects) {
        for (const relation of PROJECT_RELATIONS) {
          compareRows(section, title + ' · ' + fieldLabel(relation),
            a[relation], b[relation], ['code'], 'name', true)
        }
      }
    }
  }

  if (object(before.profile) && object(after.profile)) {
    compareFields('profile', '기본 프로필', before.profile, after.profile, ['profile_version'])
  } else {
    warnings.push('기본 프로필: Snapshot 구조 누락 또는 형식 오류')
  }
  for (const spec of COLLECTIONS) {
    const label = SNAPSHOT_SECTIONS.find(([key]) => key === spec.key)?.[1] ?? spec.key
    compareRows(spec.key, label, before[spec.key], after[spec.key],
      spec.ids, spec.label, spec.coded, spec.key === 'projects')
  }
  const known = new Set<string>(SNAPSHOT_SECTIONS.map(([key]) => key))
  for (const key of Array.from(new Set([...Object.keys(before), ...Object.keys(after)])).sort()) {
    if (!known.has(key) && (!own(before, key) || !own(after, key) || !equal(before[key], after[key]))) {
      warnings.push('미지원 Snapshot 영역: ' + key + ' — 원본 JSON 확인')
    }
  }
  return { changes, warnings }
}

export function summarizeRevisionDiff(diff: RevisionDiff) {
  const counts = { added: 0, changed: 0, removed: 0, metadata: 0 }
  for (const change of diff.changes) {
    if (change.metadata) counts.metadata += 1
    else counts[change.kind] += 1
  }
  return counts
}
