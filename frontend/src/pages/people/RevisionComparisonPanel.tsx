import { useMemo, useState } from 'react'
import { Alert, Button, Collapse, Descriptions, Flex, Segmented, Spin, Tag, Typography } from 'antd'
import { useQuery } from '@tanstack/react-query'

import { apiErrorMessage } from '@/api/errors'
import { formatCareerMonths, getPersonRevisionComparison, type RevisionItem } from '@/api/people'
import {
  compareRevisionSnapshots,
  fieldLabel,
  SNAPSHOT_SECTIONS,
  summarizeRevisionDiff,
  type RevisionChange,
} from '@/pages/people/revisionComparison'

type Filter = 'all' | 'added' | 'changed' | 'removed' | 'metadata'
const SOURCE_LABELS: Record<string, string> = {
  USER: '직접 수정', AI_CONFIRMED: 'AI 분석 확정', MIGRATION: '데이터 이관', SYSTEM: '시스템',
}
const VALUE_LABELS: Record<string, string> = {
  BEGINNER: '초급', INTERMEDIATE: '중급', ADVANCED: '고급', EXPERT: '특급', UNKNOWN: '미확정',
  PRIMARY: '주직무', SECONDARY: '부직무', EXPERIENCE: '경험직무',
  EXPLICIT: '명시', INFERRED: '추론',
  ...SOURCE_LABELS,
}
const ENUM_FIELDS = ['technical_grade', 'job_type', 'evidence_type', 'source_type']
const MONTH_FIELDS = ['career_calculated_months', 'career_confirmed_months', 'experience_months', 'duration_months']
const KIND_LABELS = { added: '추가', changed: '변경', removed: '삭제' }
const KIND_COLORS = { added: 'green', changed: 'orange', removed: 'red' }

function displayValue(value: unknown, field?: string): string {
  if (value === undefined) return '—'
  if (value === null) return '미입력'
  if (value === '') return '(빈 문자열)'
  if (typeof value === 'boolean') return value ? '예' : '아니오'
  if (typeof value === 'number' && field && MONTH_FIELDS.includes(field) && Number.isFinite(value) && value >= 0) {
    return formatCareerMonths(value)
  }
  if (typeof value === 'string' && field && ENUM_FIELDS.includes(field)) {
    return Object.prototype.hasOwnProperty.call(VALUE_LABELS, value) ? VALUE_LABELS[value] : value
  }
  if (Array.isArray(value)) {
    return value.length ? value.map(item => displayValue(item)).join('\n\n') : '(없음)'
  }
  if (typeof value === 'object') {
    const fields = Object.entries(value).filter(([key]) => key !== 'id' && key !== 'profile_version')
    return fields.length
      ? fields.map(([key, v]) => fieldLabel(key) + ': ' + displayValue(v, key)).join('\n')
      : '(표시할 항목 없음)'
  }
  return String(value)
}

const valueStyle = { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } as const
function RawSnapshots({ current, previous }: { current: RevisionItem; previous: RevisionItem | null }) {
  const rows = previous ? [previous, current] : [current]
  return (
    <Collapse items={rows.map(row => ({
      key: String(row.revision_no),
      label: 'v' + row.revision_no + ' 원본 JSON 보기',
      children: <pre style={{ ...valueStyle, fontSize: 12, margin: 0 }}>{JSON.stringify(row.snapshot, null, 2)}</pre>,
    }))} />
  )
}

function SavedSnapshot({ revision }: { revision: RevisionItem }) {
  return (
    <Collapse items={SNAPSHOT_SECTIONS.filter(([key]) =>
      Object.prototype.hasOwnProperty.call(revision.snapshot, key),
    ).map(([key, label]) => ({
      key, label,
      children: <Typography.Text style={valueStyle}>{displayValue(revision.snapshot[key])}</Typography.Text>,
    }))} />
  )
}

function ChangeRow({ change }: { change: RevisionChange }) {
  return (
    <div style={{ borderBottom: '1px solid var(--ant-color-border-secondary, #d9d9d9)', padding: '12px 0' }}>
      <Flex align="start" justify="space-between" gap={8}>
        <Typography.Text strong style={valueStyle}>
          {change.label}{change.field ? ' · ' + fieldLabel(change.field, change.section) : ''}
        </Typography.Text>
        <Tag color={change.metadata ? 'default' : KIND_COLORS[change.kind]}>
          {change.metadata ? '기록정보' : KIND_LABELS[change.kind]}
        </Tag>
      </Flex>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 12, marginTop: 8 }}>
        {[['변경 전', change.before], ['변경 후', change.after]].map(([label, value]) => (
          <div key={String(label)} style={{ minWidth: 0 }}>
            <Typography.Text type="secondary">{String(label)}</Typography.Text>
            <div style={valueStyle}>{displayValue(value, change.field)}</div>
          </div>
        ))}
      </div>
    </div>
  )
}

export function RevisionComparisonPanel({ personId, selected }: { personId: string; selected: RevisionItem }) {
  const [filter, setFilter] = useState<Filter>('all')
  const query = useQuery({
    queryKey: ['people', personId, 'revisions', 'comparison', selected.revision_no],
    queryFn: async () => {
      const { data } = await getPersonRevisionComparison(personId, selected.revision_no)
      if (data.current.revision_no !== selected.revision_no ||
        (data.previous !== null && data.previous.revision_no >= data.current.revision_no)) {
        throw new Error('Invalid revision comparison response')
      }
      return data
    },
    retry: false,
  })
  const pair = query.isSuccess ? query.data : undefined
  const diff = useMemo(() => pair?.previous
    ? compareRevisionSnapshots(pair.previous.snapshot, pair.current.snapshot) : null, [pair])
  const current = pair?.current ?? selected
  const previous = pair?.previous ?? null
  const counts = diff ? summarizeRevisionDiff(diff) : null
  const visible = diff?.changes.filter(change => filter === 'metadata' ? change.metadata
    : !change.metadata && (filter === 'all' || filter === change.kind)) ?? []

  return (
    <Flex vertical gap={16}>
      <Descriptions size="small" column={1} items={[
        { key: 'source', label: '출처', children: SOURCE_LABELS[current.source_type] ?? current.source_type },
        { key: 'actor', label: '작업자', children: current.created_by_name || '—' },
        { key: 'date', label: '생성일', children: new Date(current.created_at).toLocaleString() },
      ]} />
      {query.isError ? (
        <Alert type="error" showIcon
          message={apiErrorMessage(query.error, '이전 변경이력을 불러오지 못했습니다. 비교 결과를 표시할 수 없습니다.')}
          action={<Button size="small" onClick={() => void query.refetch()}>다시 시도</Button>}
        />
      ) : query.isPending ? <Spin /> : !previous ? (
        <>
          <Alert type="info" showIcon
            message={current.revision_no === 1 ? '최초 등록 (v1)' : '비교 기준 없음'}
            description={current.revision_no === 1
              ? '이전 버전이 없어 최초 저장 정보를 표시합니다.'
              : '이전 저장 Revision이 없습니다. 선택한 버전만 표시하며 추가·삭제 건수를 추정하지 않습니다.'}
          />
          <SavedSnapshot revision={current} />
        </>
      ) : diff && counts ? (
        <>
          <Typography.Title level={4} style={{ margin: 0 }}>
            v{previous.revision_no} → v{current.revision_no}
          </Typography.Title>
          {current.revision_no - previous.revision_no > 1 && (
            <Alert type="warning" showIcon message="중간 Revision 기록 누락"
              description="직전 저장된 버전과 비교한 누적 차이입니다. 단일 작업의 변경사항으로 해석하지 마세요." />
          )}
          {diff.warnings.length > 0 && (
            <Alert type="warning" showIcon message="일부 항목 비교 제한"
              description={<details><summary>제한 사항 {diff.warnings.length}건</summary>
                <ul>{diff.warnings.map((warning, i) => <li key={i}>{warning}</li>)}</ul>
                원본 JSON에서 확인할 수 있습니다.
              </details>}
            />
          )}
          <Flex gap={8} wrap="wrap">
            <Tag color="green">추가 {counts.added}건</Tag>
            <Tag color="orange">변경 {counts.changed}건</Tag>
            <Tag color="red">삭제 {counts.removed}건</Tag>
            <Tag>기록정보 {counts.metadata}건</Tag>
          </Flex>
          <Typography.Text type="secondary">
            행 추가·삭제는 1건, 기존 행의 필드 및 분류 관계 변경은 항목별 1건으로 집계합니다.
            명칭·출처 등 코드 기록정보는 별도 집계합니다.
          </Typography.Text>
          <Segmented<Filter> value={filter} onChange={setFilter} options={[
            { label: '전체 (' + (counts.added + counts.changed + counts.removed) + ')', value: 'all' },
            { label: '추가', value: 'added' },
            { label: '변경', value: 'changed' },
            { label: '삭제', value: 'removed' },
            { label: '기록정보', value: 'metadata' },
          ]} />
          {visible.length ? (
            <Collapse defaultActiveKey={SNAPSHOT_SECTIONS.map(([key]) => key)}
              items={SNAPSHOT_SECTIONS.flatMap(([key, label]) => {
                const rows = visible.filter(change => change.section === key)
                return rows.length ? [{
                  key, label: label + ' (' + rows.length + '건)',
                  children: rows.map((change, i) => <ChangeRow key={i} change={change} />),
                }] : []
              })}
            />
          ) : (
            <Alert type="info" showIcon message={filter !== 'all' ? '선택한 유형의 변경사항이 없습니다.'
              : diff.warnings.length ? '비교 가능한 업무정보에서 변경사항이 확인되지 않았습니다.'
                : counts.metadata ? '업무정보 변경 없음 · 기록정보 변경은 별도 확인하세요.'
                  : '변경사항이 없습니다.'} />
          )}
        </>
      ) : null}
      <RawSnapshots current={current} previous={previous} />
    </Flex>
  )
}
