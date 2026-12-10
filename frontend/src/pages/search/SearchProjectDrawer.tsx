import { useState } from 'react'
import { Alert, Button, Card, Descriptions, Drawer, Empty, Space, Spin, Tabs, Tag, Typography } from 'antd'
import { useQuery } from '@tanstack/react-query'

import { apiErrorMessage } from '@/api/errors'
import { listEvidence } from '@/api/evidence'
import { getProject } from '@/api/projects'
import { formatCareerMonths } from '@/api/people'
import { useAuthMe } from '@/app/auth'
import { EvidenceDocumentActions } from './EvidenceDocumentActions'
import { matchesSelectedProject, selectSearchProjectEvidence, type SearchProjectSelection, type SearchProjectTab } from './searchProjectEvidence'

type Props = {
  selection: SearchProjectSelection
  onClose: () => void
}

export function SearchProjectDrawer({ selection, onClose }: Props) {
  const [activeTab, setActiveTab] = useState<SearchProjectTab>(selection.initialTab)
  const auth = useAuthMe()
  const user = auth.isError ? null : auth.data
  const query = useQuery({
    queryKey: ['search', 'project-detail', user?.id, user?.role, selection.projectId],
    queryFn: () => getProject(selection.projectId),
    enabled: Boolean(user),
    retry: false,
    staleTime: 0,
  })
  const project = user && !query.isError && !query.isFetching ? query.data?.data : undefined
  const projectMatches = matchesSelectedProject(selection, project)
  const evidenceQuery = useQuery({
    queryKey: ['search', 'project-evidence', user?.id, user?.role, selection.projectId],
    queryFn: () => listEvidence({ target_type: 'PROJECT', target_id: selection.projectId }),
    enabled: Boolean(user && projectMatches && activeTab === 'evidence' && selection.evidenceIds.length),
    retry: false,
    staleTime: 0,
  })

  const evidence = selectSearchProjectEvidence(selection.evidenceIds, evidenceQuery.data?.data ?? [])

  return (
    <Drawer
      title="프로젝트 상세"
      width={600}
      open
      onClose={onClose}
      destroyOnHidden
    >
      {auth.isPending || (user && query.isFetching) ? <Spin /> : null}
      {!auth.isPending && !user ? (
        <Alert type="warning" showIcon message="프로젝트 조회 권한을 확인할 수 없습니다." />
      ) : null}
      {user && query.isError ? (
        <Alert
          type="error"
          showIcon
          message={apiErrorMessage(query.error, '프로젝트 정보를 불러오지 못했습니다.')}
          action={<Button size="small" onClick={() => void query.refetch()}>다시 확인</Button>}
        />
      ) : null}
      {user && !query.isFetching && !query.isError && !project ? (
        <Empty description="프로젝트 정보가 없습니다." />
      ) : null}
      {project && !projectMatches ? (
        <Alert type="error" showIcon message="검색 결과와 프로젝트 또는 인력 ID가 일치하지 않습니다." />
      ) : null}
      {project && projectMatches ? (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Typography.Title level={5} style={{ margin: 0 }}>{project.project_name}</Typography.Title>
          <Tabs
            activeKey={activeTab}
            onChange={(key) => setActiveTab(key === 'evidence' ? 'evidence' : 'detail')}
            destroyOnHidden
            items={[
              {
                key: 'detail',
                label: '프로젝트 정보',
                children: (
        <Descriptions column={1} size="small" bordered>
          <Descriptions.Item label="프로젝트명">{project.project_name}</Descriptions.Item>
          <Descriptions.Item label="고객명">
            {project.customer_name || '—'}
          </Descriptions.Item>
          <Descriptions.Item label="기간">
            {[project.start_date, project.end_date].filter(Boolean).join(' ~ ') || '—'}
          </Descriptions.Item>
          <Descriptions.Item label="수행기간">
            {formatCareerMonths(project.duration_months)}
          </Descriptions.Item>
          <Descriptions.Item label="역할">
            {(project.jobs ?? []).map((j) => (
              <Tag key={j.code}>{j.name || j.code}</Tag>
            ))}
          </Descriptions.Item>
          <Descriptions.Item label="기술">
            {(project.skills ?? []).map((s) => (
              <Tag key={s.code}>{s.name || s.code}</Tag>
            ))}
          </Descriptions.Item>
          <Descriptions.Item label="전문분야">
            {(project.expertise ?? []).map((e) => (
              <Tag key={e.code}>
                {e.name || e.code}
                {e.evidence_type === 'INFERRED' ? ' (추정)' : ''}
              </Tag>
            ))}
          </Descriptions.Item>
          <Descriptions.Item label="사업분야">
            {(project.business_domains ?? []).map((b) => (
              <Tag key={b.code}>{b.name || b.code}</Tag>
            ))}
          </Descriptions.Item>
          <Descriptions.Item label="고객유형">
            {(project.customer_types ?? []).map((c) => (
              <Tag key={c.code}>{c.name || c.code}</Tag>
            ))}
          </Descriptions.Item>
          <Descriptions.Item label="책임/역할 설명">
            <Typography.Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}>
              {project.responsibilities || '—'}
            </Typography.Paragraph>
          </Descriptions.Item>
          <Descriptions.Item label="요약">
            <Typography.Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}>
              {project.project_summary || '—'}
            </Typography.Paragraph>
          </Descriptions.Item>
        </Descriptions>
                ),
              },
              {
                key: 'evidence',
                label: `검색 근거 (${selection.evidenceIds.length})`,
                children: (
                  <Space direction="vertical" size={12} style={{ width: '100%' }}>
                    <Typography.Text type="secondary">
                      검색 결과에 연결된 근거만 표시합니다. 전체 프로젝트 근거 수와 다를 수 있습니다.
                    </Typography.Text>
                    {!selection.evidenceIds.length ? (
                      <Empty description="검색 결과에 연결된 프로젝트 근거가 없습니다." />
                    ) : evidenceQuery.isError ? (
                      <Alert
                        type="error"
                        showIcon
                        message={apiErrorMessage(evidenceQuery.error, '프로젝트 근거를 불러오지 못했습니다.')}
                        action={<Button size="small" loading={evidenceQuery.isFetching} onClick={() => void evidenceQuery.refetch()}>다시 확인</Button>}
                      />
                    ) : evidenceQuery.isPending || evidenceQuery.isFetching ? (
                      <Spin />
                    ) : (
                      <>
                        {evidence.missingCount > 0 ? (
                          <Alert type="warning" showIcon message={`현재 조회할 수 없는 검색 근거가 ${evidence.missingCount}건 있습니다.`} />
                        ) : null}
                        {!evidence.items.length ? <Empty description="조회 가능한 검색 근거가 없습니다." /> : null}
                        {evidence.items.map((item) => (
                          <Card size="small" key={item.id}>
                            <Space direction="vertical" size={6} style={{ width: '100%' }}>
                              <Typography.Text strong>{item.document?.title || item.document?.original_filename || '문서'}</Typography.Text>
                              <Typography.Text type="secondary">
                                {[
                                  item.document?.original_filename,
                                  item.document?.version_no != null ? `v${item.document.version_no}` : null,
                                  item.page_no != null ? `${item.page_no}페이지` : null,
                                  item.extraction_method,
                                ].filter(Boolean).join(' · ') || '문서 정보 없음'}
                              </Typography.Text>
                              <Typography.Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}>
                                {item.quote_text || '인용 문구 없음'}
                              </Typography.Paragraph>
                              <EvidenceDocumentActions
                                documentId={item.document?.id}
                                versionNo={item.document?.version_no}
                                pageNo={item.page_no}
                              />
                            </Space>
                          </Card>
                        ))}
                      </>
                    )}
                  </Space>
                ),
              },
            ]}
          />
        </Space>
      ) : null}
    </Drawer>
  )
}
