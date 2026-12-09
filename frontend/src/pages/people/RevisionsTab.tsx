import { useState } from 'react'
import { Alert, Button, Drawer, Pagination, Space, Spin, Table, Typography } from 'antd'
import { useQuery } from '@tanstack/react-query'
import type { ColumnsType } from 'antd/es/table'

import { apiErrorMessage } from '@/api/errors'
import { listPersonRevisions, type RevisionItem } from '@/api/people'
import {
  changeRevisionPage,
  createRevisionPageState,
  reconcileRevisionPage,
} from '@/pages/people/revisionPageState'

const revisionColumns: ColumnsType<RevisionItem> = [
  { title: 'Revision', dataIndex: 'revision_no', width: 100, render: (v) => `v${v}` },
  { title: 'Source', dataIndex: 'source_type', width: 140 },
  {
    title: '작업자',
    dataIndex: 'created_by_name',
    width: 140,
    render: (v?: string | null) => v || '—',
  },
  {
    title: '생성일',
    dataIndex: 'created_at',
    render: (v: string) => new Date(v).toLocaleString(),
  },
]

// Mounted only by the ADMIN-only tab in PeopleDetailPage.
// The personId key resets page and selected snapshot when navigating to another person.
export function RevisionsTab({ personId }: { personId: string }) {
  const [paging, setPaging] = useState(createRevisionPageState)
  const [selectedRevision, setSelectedRevision] = useState<RevisionItem | null>(null)

  const query = useQuery({
    queryKey: ['people', personId, 'revisions', paging.page, paging.pageSize],
    queryFn: () => listPersonRevisions(personId, paging.page, paging.pageSize),
    enabled: Boolean(personId),
  })

  const meta = query.data?.meta
  // Only reconcile a completed response for this query, and only decrease the page.
  const reconciled =
    query.isSuccess && !query.isFetching && meta
      ? reconcileRevisionPage(paging, meta.total)
      : paging
  if (reconciled !== paging) setPaging(reconciled)

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      {query.isError ? (
        <Alert
          type="error"
          showIcon
          message={apiErrorMessage(query.error, '변경이력을 불러오지 못했습니다.')}
          action={<Button size="small" onClick={() => void query.refetch()}>다시 시도</Button>}
        />
      ) : query.isPending || reconciled !== paging || !meta ? (
        <Spin />
      ) : (
        <>
          <Typography.Text type="secondary">전체 변경이력 {meta.total}건</Typography.Text>
          <Table
            rowKey={(r) => String(r.revision_no)}
            loading={query.isFetching}
            columns={revisionColumns}
            dataSource={query.data?.data ?? []}
            pagination={false}
            locale={{ emptyText: '등록된 변경이력이 없습니다.' }}
            onRow={(row) => ({
              onClick: () => setSelectedRevision(row),
              style: { cursor: 'pointer' },
            })}
          />
          <Pagination
            current={paging.page}
            pageSize={paging.pageSize}
            total={meta.total}
            showSizeChanger
            pageSizeOptions={[10, 20, 50]}
            showTotal={(total, range) => total > 0 ? `${range[0]}–${range[1]} / ${total}건` : '0건'}
            onChange={(page, pageSize) => {
              setSelectedRevision(null)
              setPaging((current) => changeRevisionPage(current, page, pageSize))
            }}
          />
        </>
      )}
      <Drawer
        title={selectedRevision ? `Revision v${selectedRevision.revision_no}` : 'Revision'}
        open={selectedRevision !== null}
        onClose={() => setSelectedRevision(null)}
        width={560}
      >
        {selectedRevision ? (
          <>
            <Typography.Paragraph>
              {selectedRevision.source_type} · {selectedRevision.created_by_name || '—'} ·{' '}
              {new Date(selectedRevision.created_at).toLocaleString()}
            </Typography.Paragraph>
            <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12 }}>
              {JSON.stringify(selectedRevision.snapshot, null, 2)}
            </pre>
          </>
        ) : null}
      </Drawer>
    </Space>
  )
}
