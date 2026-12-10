import { Alert, Descriptions, Drawer, Empty, Space, Spin, Typography } from 'antd'
import { useQuery } from '@tanstack/react-query'

import { EvidenceDocumentActions } from './EvidenceDocumentActions'
import { apiErrorMessage } from '@/api/errors'
import { getEvidence } from '@/api/evidence'
import { useAuthMe } from '@/app/auth'

type Props = {
  evidenceId: string | null
  open: boolean
  onClose: () => void
}

export function SearchEvidenceDrawer({ evidenceId, open, onClose }: Props) {
  const auth = useAuthMe()
  const user = auth.isError ? null : auth.data
  const query = useQuery({
    queryKey: ['search', 'evidence-detail', user?.id, user?.role, evidenceId],
    queryFn: () => getEvidence(evidenceId!),
    enabled: open && Boolean(evidenceId && user),
    retry: false,
  })

  const evidence = user && !query.isError && !query.isFetching ? query.data?.data : undefined

  return (
    <Drawer title="근거 상세" width={520} open={open} onClose={onClose} destroyOnHidden>
      {auth.isPending || query.isFetching ? <Spin /> : null}
      {!auth.isPending && !user ? <Alert type="warning" showIcon message="근거 조회 권한을 확인할 수 없습니다." /> : null}
      {query.isError ? (
        <Alert
          type="error"
          showIcon
          message={apiErrorMessage(query.error, '근거 정보를 불러오지 못했습니다.')}
        />
      ) : null}
      {user && !query.isFetching && !query.isError && !evidence ? (
        <Empty description="근거 정보가 없습니다." />
      ) : null}
      {evidence ? (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <EvidenceDocumentActions
            documentId={evidence.document?.id}
            versionNo={evidence.document?.version_no}
            pageNo={evidence.page_no}
          />
          <Descriptions column={1} size="small" bordered>
            <Descriptions.Item label="문서 제목">
              {evidence.document?.title || '—'}
            </Descriptions.Item>
            <Descriptions.Item label="원본 파일명">
              {evidence.document?.original_filename || '—'}
            </Descriptions.Item>
            <Descriptions.Item label="버전">
              {evidence.document?.version_no != null
                ? `v${evidence.document.version_no}`
                : '—'}
            </Descriptions.Item>
            <Descriptions.Item label="페이지">
              {evidence.page_no != null ? evidence.page_no : '—'}
            </Descriptions.Item>
            <Descriptions.Item label="추출 방식">
              {evidence.extraction_method || '—'}
            </Descriptions.Item>
            <Descriptions.Item label="인용 문구">
              <Typography.Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}>
                {evidence.quote_text || '—'}
              </Typography.Paragraph>
            </Descriptions.Item>
            <Descriptions.Item label="근거 대상">
              {(evidence.links ?? []).length === 0
                ? '—'
                : evidence.links.map((link, idx) => (
                    <div key={`${link.target_type}-${idx}`}>
                      {link.target_type}
                      {link.field_name ? ` · ${link.field_name}` : ''}
                      {link.relation_type ? ` (${link.relation_type})` : ''}
                    </div>
                  ))}
            </Descriptions.Item>
          </Descriptions>
        </Space>
      ) : null}
    </Drawer>
  )
}
