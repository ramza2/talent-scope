import { useRef, useState } from 'react'
import { Alert, Button, Space, Typography } from 'antd'
import { DownloadOutlined, FileTextOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'

import { documentPreviewUrl, downloadDocumentBlob, getDocument } from '@/api/documents'
import { apiErrorMessage } from '@/api/errors'
import { useAuthMe } from '@/app/auth'
import { createEvidenceDownloadGate, resolveEvidenceDocument } from './evidenceDocumentAccess'

const runDownload = createEvidenceDownloadGate()

type Props = {
  documentId?: string | null
  versionNo?: number | null
  pageNo?: number | null
}

export function EvidenceDocumentActions({ documentId, versionNo, pageNo }: Props) {
  const auth = useAuthMe()
  const user = auth.data
  if (!documentId) return <Typography.Text type="secondary">연결된 원본 문서가 없습니다.</Typography.Text>
  if (auth.isError || !user) {
    return <Typography.Text type="secondary">
      {auth.isPending ? '로그인 확인 중…' : '문서 조회 권한을 확인할 수 없습니다.'}
    </Typography.Text>
  }
  return (
    <AuthorizedDocumentActions
      key={JSON.stringify([user.id, user.role, documentId, versionNo ?? null])}
      documentId={documentId}
      versionNo={versionNo}
      pageNo={pageNo}
      userId={user.id}
      role={user.role}
    />
  )
}

function AuthorizedDocumentActions({
  documentId, versionNo, pageNo, userId, role,
}: Props & { documentId: string; userId: string; role: 'ADMIN' | 'USER' }) {
  const downloadPending = useRef(false)
  const [downloading, setDownloading] = useState(false)
  const [downloadError, setDownloadError] = useState<string | null>(null)
  const query = useQuery({
    queryKey: ['search', 'evidence-document', userId, role, documentId],
    queryFn: () => getDocument(documentId),
    retry: false,
    staleTime: 0,
  })

  if (query.isError) {
    return (
      <Space wrap size={4}>
        <Typography.Text type="danger">
          {apiErrorMessage(query.error, '문서 정보를 확인하지 못했습니다.')}
        </Typography.Text>
        <Button size="small" loading={query.isFetching} onClick={() => void query.refetch()}>
          다시 확인
        </Button>
      </Space>
    )
  }
  if (query.isPending || query.isFetching) {
    return <Typography.Text type="secondary">문서 정보 확인 중…</Typography.Text>
  }

  const access = resolveEvidenceDocument(documentId, versionNo, query.data?.data, role)
  if (access.kind !== 'ready') {
    return (
      <Typography.Text type="secondary">
        {access.kind === 'mismatch' ? '근거 문서의 ID 또는 버전이 일치하지 않습니다.' : '원본 문서를 확인할 수 없습니다.'}
      </Typography.Text>
    )
  }

  const onDownload = async () => {
    if (downloadPending.current) return
    downloadPending.current = true
    setDownloadError(null)
    setDownloading(true)
    try {
      const started = await runDownload(JSON.stringify([userId, role, access.documentId]), async () => {
        const blob = await downloadDocumentBlob(access.documentId)
        const url = URL.createObjectURL(blob)
        try {
          const anchor = document.createElement('a')
          anchor.href = url
          anchor.download = access.filename
          document.body.appendChild(anchor)
          try {
            anchor.click()
          } finally {
            anchor.remove()
          }
        } finally {
          window.setTimeout(() => URL.revokeObjectURL(url), 1000)
        }
      })
      if (!started) setDownloadError('같은 문서를 이미 다운로드하고 있습니다.')
    } catch (error) {
      setDownloadError(apiErrorMessage(error, '원본 다운로드에 실패했습니다.'))
    } finally {
      downloadPending.current = false
      setDownloading(false)
    }
  }

  return (
    <Space direction="vertical" size={4}>
      {access.deleted ? <Typography.Text type="warning">삭제된 문서 버전 (관리자 조회)</Typography.Text> : null}
      <Space wrap size={[4, 4]}>
        <Button
          size="small"
          icon={<FileTextOutlined />}
          href={access.preview ? documentPreviewUrl(access.documentId, pageNo) : undefined}
          target="_blank"
          rel="noopener noreferrer"
          disabled={!access.preview}
        >
          미리보기
        </Button>
        <Button size="small" icon={<DownloadOutlined />} loading={downloading} onClick={() => void onDownload()}>
          원본 다운로드
        </Button>
      </Space>
      {!access.preview ? <Typography.Text type="secondary">미리보기를 지원하지 않습니다. 원본 다운로드를 이용하세요.</Typography.Text> : null}
      {downloadError ? <Alert type="warning" showIcon message={downloadError} /> : null}
    </Space>
  )
}
