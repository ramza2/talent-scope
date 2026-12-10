import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert,
  Button,
  Drawer,
  Input,
  Modal,
  Pagination,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
  Upload,
  message,
} from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ColumnsType } from 'antd/es/table'
import type { Key } from 'react'
import type { UploadFile } from 'antd/es/upload/interface'
import { useNavigate } from 'react-router-dom'

import { apiErrorMessage } from '@/api/errors'
import { createAnalysis, listAnalyses } from '@/api/analyses'
import { listCodes } from '@/api/codes'
import {
  deleteDocument,
  documentPreviewUrl,
  downloadDocumentBlob,
  formatFileSize,
  listPersonDocuments,
  promoteExistingPersonDocuments,
  promoteDocumentVersion,
  restoreDocument,
  type DocumentListItem,
} from '@/api/documents'
import { VersionUploadUncertainError, VersionUploadValidationError, matchesVersionTarget, type VersionTarget } from '@/api/documentVersionUpload'
import { DOCUMENT_UPLOAD_ACCEPT, DocumentUploadInputError, DocumentUploadUncertainError, countDocumentProcessing, documentFileIssue, uploadProgressLabel, type RegistrationSummary, type UploadProgress } from '@/api/documentUploadFeedback'
import {
  DOCUMENT_PAGE_SIZES, DOCUMENT_STATUS_OPTIONS, documentStatusLabel,
  createDocumentListFilters, changeDocumentFilters, changeDocumentPage,
  resetDocumentFilters, getDocumentPage, selectVisibleReadyIds, getDocumentHistory, getDocumentInventory,
} from './documentListState'

type Props = {
  personId: string
  viewerId: string | undefined
  viewerRole: 'ADMIN' | 'USER' | undefined
  isAdmin: boolean
  onChanged: () => Promise<void>
}

function previewUnavailableTooltip(row: DocumentListItem): string {
  if (row.processing_status === 'READY') {
    return '미리보기를 지원하지 않는 문서입니다. AI 분석용 텍스트는 정상 추출되었습니다.'
  }
  if (row.processing_status === 'UPLOADED' || row.processing_status === 'PROCESSING') {
    return '문서 처리 중입니다. 처리 완료 후 미리보기 가능 여부가 결정됩니다.'
  }
  if (row.processing_status === 'FAILED') {
    return '미리보기를 사용할 수 없습니다. 원본 파일은 다운로드할 수 있습니다.'
  }
  return '미리보기를 사용할 수 없습니다. 원본 파일을 다운로드해 확인해 주세요.'
}

type FileDocTypeSource = 'manual' | 'suggested'

type FileDocTypeState = {
  documentTypeCode?: string
  source: FileDocTypeSource | null
}

/** High-confidence filename rules aligned with backend `_suggest_doc_type` (no DOC-OTHER fallback). */
export function suggestDocTypeFromFilename(filename: string): string | undefined {
  const lower = filename.toLowerCase()
  const mapping: Array<[readonly string[], string]> = [
    [['이력서', 'resume', 'cv'], 'DOC-RESUME'],
    [['경력기술', 'career'], 'DOC-CAREER'],
    [['프로필', 'profile'], 'DOC-PROFILE'],
    [['자격', 'cert'], 'DOC-CERT'],
    [['kosa', '경력증명'], 'DOC-KOSA'],
    [['포트폴리오', 'portfolio'], 'DOC-PORTFOLIO'],
    [['학력', 'diploma', '졸업'], 'DOC-EDU'],
  ]
  for (const [keys, code] of mapping) {
    if (keys.some((k) => lower.includes(k))) {
      return code
    }
  }
  return undefined
}

/** Merge per-file DOC_TYPE state keyed by UploadFile.uid; never overwrite manual picks. */
export function mergeFileDocTypeState(
  files: UploadFile[],
  prev: Record<string, FileDocTypeState>,
  activeCodes: ReadonlySet<string>,
): Record<string, FileDocTypeState> {
  const next: Record<string, FileDocTypeState> = {}
  for (const file of files) {
    const existing = prev[file.uid]
    if (existing?.source === 'manual') {
      next[file.uid] = existing
      continue
    }
    const name = file.name || file.originFileObj?.name || ''
    const suggested = suggestDocTypeFromFilename(name)
    if (suggested && activeCodes.has(suggested)) {
      next[file.uid] = { documentTypeCode: suggested, source: 'suggested' }
    } else {
      next[file.uid] = { documentTypeCode: undefined, source: null }
    }
  }
  return next
}

function statusTag(status: string) {
  const color =
    status === 'READY'
      ? 'success'
      : status === 'FAILED'
        ? 'error'
        : status === 'PROCESSING'
          ? 'processing'
          : 'default'
  return <Tag color={color}>{documentStatusLabel(status)}</Tag>
}

export function DocumentsTab({ personId, viewerId, viewerRole, isAdmin, onChanged }: Props) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [uploadOpen, setUploadOpen] = useState(false)
  const uploadBusy = useRef(false)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [uploadBlocked, setUploadBlocked] = useState(false)
  const [uploadProgress, setUploadProgress] = useState<UploadProgress | null>(null)
  const [versionProgress, setVersionProgress] = useState<UploadProgress | null>(null)
  const [lastRegistration, setLastRegistration] = useState<RegistrationSummary | null>(null)
  const [fileList, setFileList] = useState<UploadFile[]>([])
  const [fileDocTypes, setFileDocTypes] = useState<Record<string, FileDocTypeState>>(
    {},
  )
  const [showDeleted, setShowDeleted] = useState(false)
  const [selectedKeys, setSelectedKeys] = useState<Key[]>([])
  const [listFilters, setListFilters] = useState(createDocumentListFilters)
  const [historyGroupId, setHistoryGroupId] = useState<string | null>(null)
  const [versionTarget, setVersionTarget] = useState<DocumentListItem | null>(null)
  const [versionFiles, setVersionFiles] = useState<UploadFile[]>([])
  const [blockedVersionGroups, setBlockedVersionGroups] = useState<string[]>([])
  const versionBusy = useRef(false)
  const [versionError, setVersionError] = useState<string | null>(null)
  const downloadInFlight = useRef(new Set<string>())
  const [downloadingIds, setDownloadingIds] = useState<string[]>([])
  const [previousSelectionScope, setPreviousSelectionScope] = useState('')
  const [modal, modalContext] = Modal.useModal()
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const includeDeleted = isAdmin && showDeleted
  const docsKey = ['people', personId, 'documents', { viewerId, viewerRole, isAdmin, includeDeleted }] as const

  const docsQuery = useQuery({
    queryKey: docsKey,
    queryFn: () => listPersonDocuments(personId, { includeDeleted }),
    enabled: Boolean(viewerId),
    refetchInterval: (query) => {
      const items = query.state.data?.data ?? []
      const pending = items.some(
        (d) =>
          d.processing_status === 'UPLOADED' || d.processing_status === 'PROCESSING',
      )
      return pending ? 3000 : false
    },
  })

  const analysesQuery = useQuery({
    queryKey: ['analyses', { person_id: personId }],
    queryFn: () =>
      listAnalyses({
        person_id: personId,
        page: 1,
        page_size: 20,
        sort: 'created_desc',
      }),
    enabled: isAdmin,
    refetchInterval: (query) => {
      const items = query.state.data?.data ?? []
      const active = items.some(
        (a) =>
          a.status === 'DEFERRED' ||
          a.status === 'QUEUED' ||
          a.status === 'PROCESSING',
      )
      return active ? 3000 : false
    },
  })

  const hasActiveAnalysis = useMemo(() => {
    const items = analysesQuery.data?.data ?? []
    return items.some(
      (a) =>
        a.status === 'DEFERRED' ||
        a.status === 'QUEUED' ||
        a.status === 'PROCESSING',
    )
  }, [analysesQuery.data])

  const docTypesQuery = useQuery({
    queryKey: ['codes', 'DOC_TYPE', 'active'],
    queryFn: () => listCodes({ type: 'DOC_TYPE', active: true }),
    enabled: uploadOpen && isAdmin && Boolean(viewerId),
  })

  const docTypeOptions = useMemo(
    () =>
      (docTypesQuery.data?.data ?? []).map((c) => ({
        value: c.code,
        label: `${c.name} (${c.code})`,
      })),
    [docTypesQuery.data],
  )

  const activeDocTypeCodes = useMemo(
    () => new Set(docTypeOptions.map((o) => o.value)),
    [docTypeOptions],
  )

  useEffect(() => {
    if (!uploadOpen) return
    if (docTypesQuery.isLoading) return
    setFileDocTypes((prev) =>
      mergeFileDocTypeState(fileList, prev, activeDocTypeCodes),
    )
  }, [uploadOpen, fileList, activeDocTypeCodes, docTypesQuery.isLoading])

  const filesMissingDocType = useMemo(
    () =>
      fileList.filter((file) => !activeDocTypeCodes.has(fileDocTypes[file.uid]?.documentTypeCode ?? '')),
    [fileList, fileDocTypes, activeDocTypeCodes],
  )

  const fileIssues = fileList.filter((file) => documentFileIssue(file.originFileObj))
  const canUpload =
    isAdmin && Boolean(viewerId) && !uploadBlocked &&
    fileList.length > 0 && fileIssues.length === 0 &&
    filesMissingDocType.length === 0 &&
    docTypesQuery.isSuccess && !docTypesQuery.isFetching

  const resetUploadModal = () => {
    setUploadOpen(false)
    setFileList([])
    setFileDocTypes({})
    setUploadError(null)
    setUploadProgress(null)
  }

  const invalidateLocal = async () => {
    await queryClient.invalidateQueries({ queryKey: ['people', personId, 'documents'] })
    await onChanged()
  }

  const uploadMutation = useMutation({
    retry: false,
    mutationFn: async () => {
      if (!currentAdmin() || !canUpload) throw new DocumentUploadInputError('파일과 문서 종류 또는 조회 권한을 다시 확인해 주세요.')
      if (fileList.length === 0) throw new Error('업로드할 파일을 선택하세요.')
      if (filesMissingDocType.length > 0) {
        const names = filesMissingDocType
          .map((f) => f.name || f.originFileObj?.name || f.uid)
          .join(', ')
        throw new Error(`문서 종류를 선택하세요: ${names}`)
      }
      const items = []
      for (const item of fileList) {
        if (!item.originFileObj) continue
        const code = fileDocTypes[item.uid]?.documentTypeCode
        if (!code) continue
        items.push({
          file: item.originFileObj as File,
          documentTypeCode: code,
        })
      }
      if (items.length === 0) throw new Error('업로드할 파일을 선택하세요.')
      if (items.length !== fileList.length) {
        throw new Error('선택한 파일 정보를 확인할 수 없습니다.')
      }
      return promoteExistingPersonDocuments({
        personId,
        items,
        mode: 'NEW_GROUP',
        isCurrent: currentAdmin,
        onProgress: (progress) => { if (mounted.current) setUploadProgress(progress) },
      })
    },
    onSuccess: async (result) => {
      if (currentAdmin()) {
        const summary = result.registrationSummary
        setLastRegistration(summary)
        message.success(`문서 등록 완료 · 신규 ${summary.newCount}건 · 재사용 ${summary.reusedCount}건`)
        resetUploadModal()
        setSelectedKeys([])
        setShowDeleted(false)
        setListFilters(resetDocumentFilters)
      }
      try {
        await invalidateLocal()
        await queryClient.invalidateQueries({ queryKey: ['analyses', { person_id: personId }] })
      } catch {
        if (currentAdmin()) message.warning('등록은 완료됐지만 목록 갱신에 실패했습니다. 새로고침해 주세요.')
      }
    },
    onError: (error) => {
      if (!mounted.current) return
      if (error instanceof DocumentUploadUncertainError) {
        setUploadBlocked(true)
        void queryClient.invalidateQueries({ queryKey: ['people', personId, 'documents'] })
      }
      setUploadError(error instanceof DocumentUploadUncertainError || error instanceof DocumentUploadInputError
        ? error.message : apiErrorMessage(error, '문서 업로드에 실패했습니다.'))
    },
    onSettled: () => { if (mounted.current) setUploadProgress(null) },
  })

  const submitUpload = async () => {
    if (!canUpload || uploadBusy.current || uploadMutation.isPending || !currentAdmin()) return
    uploadBusy.current = true
    setUploadError(null)
    try {
      await uploadMutation.mutateAsync()
    } catch {
      // Inline mutation feedback; never retry automatically.
    } finally {
      uploadBusy.current = false
    }
  }

  const deleteMutation = useMutation({
    mutationFn: (id: string) => deleteDocument(id),
    onSuccess: async (_data, deletedId) => {
      setSelectedKeys((prev) => prev.filter((key) => String(key) !== deletedId))
      message.success('문서를 삭제했습니다.')
      await invalidateLocal()
    },
    onError: (error) => message.error(apiErrorMessage(error, '문서 삭제에 실패했습니다.')),
  })

  const restoreMutation = useMutation({
    mutationFn: (id: string) => restoreDocument(id),
    onSuccess: async () => {
      message.success('문서를 복원했습니다.')
      await invalidateLocal()
    },
    onError: (error) => message.error(apiErrorMessage(error, '문서 복원에 실패했습니다.')),
  })

  const analysisMutation = useMutation({
    mutationFn: (documentIds: string[]) =>
      createAnalysis({
        person_id: personId,
        document_ids: documentIds,
        analysis_type: 'PROFILE',
      }),
    onSuccess: async (res) => {
      message.success('AI 상세 분석을 시작했습니다.')
      setSelectedKeys([])
      await invalidateLocal()
      await queryClient.invalidateQueries({ queryKey: ['analyses'] })
      await queryClient.invalidateQueries({
        queryKey: ['analyses', { person_id: personId }],
      })
      navigate(`/analyses/${res.data.analysis_id}`)
    },
    onError: (error) =>
      message.error(apiErrorMessage(error, 'AI 상세 분석 시작에 실패했습니다.')),
  })

  const currentAdmin = () => {
    const actor = queryClient.getQueryState<{ id: string; role: string } | null>(['auth', 'me'])
    return mounted.current && isAdmin && Boolean(viewerId) &&
      actor?.status === 'success' && actor.data?.id === viewerId && actor.data?.role === 'ADMIN'
  }

  const resetVersionModal = () => {
    setVersionTarget(null)
    setVersionFiles([])
    setVersionError(null)
    setVersionProgress(null)
  }

  const versionMutation = useMutation({
    retry: false,
    mutationFn: ({ target, file }: { target: VersionTarget; file: File }) =>
      promoteDocumentVersion(target, file, currentAdmin, (progress) => { if (mounted.current) setVersionProgress(progress) }),
    onSuccess: async (result) => {
      const reused = (result.data.reused_document_ids ?? []).length > 0
      if (currentAdmin()) {
        setLastRegistration(result.registrationSummary)
        message.success(reused
          ? '동일한 기존 버전을 재사용했습니다. 새 버전 생성 및 문서 처리는 수행하지 않습니다.'
          : '새 버전을 등록했습니다. 기존 원본은 보존되며 문서 처리 후 기존 자동 분석 절차가 진행됩니다.')
        resetVersionModal()
        setSelectedKeys([])
        setShowDeleted(false)
        setListFilters((current) => resetDocumentFilters(current))
      }
      // A successful resolve is already committed. A subsequent refresh
      // failure must not turn it into a retryable upload failure.
      try {
        await invalidateLocal()
        await queryClient.invalidateQueries({ queryKey: ['analyses', { person_id: personId }] })
      } catch {
        if (currentAdmin()) message.warning('등록은 완료됐지만 목록 갱신에 실패했습니다. 새로고침해 주세요.')
      }
    },
    onError: (error, variables) => {
      if (!mounted.current) return
      const uncertain = error instanceof VersionUploadUncertainError || error instanceof DocumentUploadUncertainError
      if (uncertain) {
        setBlockedVersionGroups((prev) => [...new Set([...prev, variables.target.groupId])])
      }
      if (uncertain || error instanceof VersionUploadValidationError) {
        void queryClient.invalidateQueries({ queryKey: ['people', personId, 'documents'] })
      }
      setVersionError(error instanceof VersionUploadUncertainError || error instanceof VersionUploadValidationError ||
        error instanceof DocumentUploadUncertainError || error instanceof DocumentUploadInputError
        ? error.message : apiErrorMessage(error, '새 버전 등록에 실패했습니다.'))
    },
    onSettled: () => { if (mounted.current) setVersionProgress(null) },
  })

  const allDocs = viewerId && docsQuery.isSuccess ? docsQuery.data.data : []
  const toVersionTarget = (row: DocumentListItem): VersionTarget => ({
    personId, documentId: row.document_id, groupId: row.document_group_id,
    typeCode: row.document_type_code, versionNo: row.version_no,
  })
  const canOpenVersion = (row: DocumentListItem) =>
    isAdmin && Boolean(viewerId) && row.is_latest && !row.deleted_at &&
    !blockedVersionGroups.includes(row.document_group_id) && docsQuery.isSuccess &&
    !docsQuery.isFetching && !uploadOpen && !uploadMutation.isPending &&
    !uploadBlocked && !versionMutation.isPending
  const openVersion = (row: DocumentListItem) => {
    if (!canOpenVersion(row) || versionBusy.current || !currentAdmin()) return
    setHistoryGroupId(null)
    setVersionFiles([])
    setVersionError(null)
    setVersionTarget(row)
  }
  const currentVersionTarget = versionTarget ? toVersionTarget(versionTarget) : null
  const targetStillListed = currentVersionTarget != null && allDocs.some((row) =>
    matchesVersionTarget(currentVersionTarget, { ...row, person_id: personId }))
  const versionFile = versionFiles.length === 1 ? versionFiles[0].originFileObj : undefined
  const canRegisterVersion = isAdmin && Boolean(viewerId) && Boolean(currentVersionTarget) &&
    targetStillListed && !documentFileIssue(versionFile) &&
    !docsQuery.isFetching && !uploadOpen && !uploadMutation.isPending &&
    !versionMutation.isPending && !blockedVersionGroups.includes(currentVersionTarget?.groupId ?? '')
  const submitVersion = async () => {
    if (!canRegisterVersion || !currentVersionTarget || !versionFile ||
        versionBusy.current || !currentAdmin()) return
    versionBusy.current = true
    setVersionError(null)
    try {
      await versionMutation.mutateAsync({ target: currentVersionTarget, file: versionFile })
    } catch {
      // The mutation's onError owns feedback; never retry automatically.
    } finally {
      versionBusy.current = false
    }
  }
  const documentPage = getDocumentPage(allDocs, listFilters, includeDeleted)
  const inventory = getDocumentInventory(allDocs, includeDeleted)
  const processing = countDocumentProcessing(allDocs)
  const recentProcessing = lastRegistration && docsQuery.isSuccess
    ? countDocumentProcessing(allDocs, lastRegistration.documentIds) : null
  const historyRows = getDocumentHistory(allDocs, historyGroupId, includeDeleted)
  if (docsQuery.isSuccess && documentPage.page !== listFilters.page) {
    setListFilters((current) => ({ ...current, page: documentPage.page }))
  }

  const typeOptions = Array.from(new Map(allDocs.map((doc) => [
    doc.document_type_code,
    { value: doc.document_type_code, label: doc.document_type_name || doc.document_type_code },
  ])).values()).sort((a, b) => a.label.localeCompare(b.label, 'ko-KR'))

  const readyIds = selectVisibleReadyIds(documentPage.rows, documentPage.rows.map((row) => row.document_id))
  const selectionScope = JSON.stringify([personId, viewerId, viewerRole, isAdmin, includeDeleted, listFilters, readyIds])
  const scopeMatches = previousSelectionScope === selectionScope
  if (!scopeMatches) {
    setPreviousSelectionScope(selectionScope)
    setSelectedKeys([])
  }
  const visibleSelectedKeys = isAdmin && scopeMatches
    ? selectVisibleReadyIds(documentPage.rows, selectedKeys)
    : []

  const applyFilters = (patch: Parameters<typeof changeDocumentFilters>[1]) => {
    setSelectedKeys([])
    setListFilters((current) => changeDocumentFilters(current, patch))
  }

  const canStartAnalysis = isAdmin && visibleSelectedKeys.length > 0 &&
    docsQuery.isSuccess && !docsQuery.isFetching &&
    analysesQuery.isSuccess && !analysesQuery.isFetching &&
    !hasActiveAnalysis && !analysisMutation.isPending && !versionTarget && !versionMutation.isPending &&
    !uploadOpen && !uploadMutation.isPending && !uploadBlocked && blockedVersionGroups.length === 0

  const startAnalysis = () => {
    if (!canStartAnalysis) return
    const ids = [...visibleSelectedKeys]
    const actorStillValid = () => {
      const actor = queryClient.getQueryState<{ id: string; role: string } | null>(['auth', 'me'])
      return mounted.current && actor?.status === 'success' &&
        actor.data?.id === viewerId && actor.data?.role === 'ADMIN'
    }
    modal.confirm({
      title: 'AI 상세 분석을 시작할까요?',
      content: `현재 페이지에서 선택한 문서 ${ids.length}건으로 PROFILE 분석을 요청합니다.`,
      okText: '시작',
      cancelText: '취소',
      onOk: async () => {
        if (!actorStillValid()) {
          message.warning('조회 대상 또는 권한이 변경되었습니다. 문서를 다시 선택해 주세요.')
          return
        }
        const latest = await queryClient.fetchQuery({
          queryKey: docsKey,
          queryFn: () => listPersonDocuments(personId, { includeDeleted }),
          staleTime: 0,
        }).catch((error: unknown) => {
          message.error(apiErrorMessage(error, '문서 상태를 다시 확인하지 못했습니다.'))
          return undefined
        })
        if (!latest) return
        const current = getDocumentPage(latest.data, listFilters, includeDeleted)
        const valid = selectVisibleReadyIds(current.rows, ids)
        if (!actorStillValid() || current.page !== documentPage.page ||
            valid.length !== ids.length || valid.some((id, index) => id !== ids[index])) {
          setSelectedKeys([])
          message.warning('문서 상태 또는 목록이 변경되었습니다. 문서를 다시 선택해 주세요.')
          return
        }
        return analysisMutation.mutateAsync(ids)
      },
    })
  }

  const onDownload = async (doc: DocumentListItem) => {
    const id = doc.document_id
    if (!viewerId || doc.deleted_at || downloadInFlight.current.has(id)) return
    const sameViewer = () => {
      const actor = queryClient.getQueryState<{ id: string; role: string } | null>(['auth', 'me'])
      return mounted.current && actor?.status === 'success' &&
        actor.data?.id === viewerId && actor.data?.role === viewerRole
    }
    if (!sameViewer()) return
    downloadInFlight.current.add(id)
    setDownloadingIds((prev) => [...prev, id])
    try {
      const blob = await downloadDocumentBlob(id)
      if (!sameViewer()) return
      const url = URL.createObjectURL(blob)
      try {
        const a = document.createElement('a')
        a.href = url
        a.download = doc.original_filename
        document.body.appendChild(a)
        try {
          a.click()
        } finally {
          a.remove()
        }
      } finally {
        window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      }
    } catch (error) {
      if (sameViewer()) message.error(apiErrorMessage(error, '다운로드에 실패했습니다.'))
    } finally {
      downloadInFlight.current.delete(id)
      if (mounted.current) setDownloadingIds((prev) => prev.filter((key) => key !== id))
    }
  }

  const renderFileActions = (row: DocumentListItem) => {
    if (row.deleted_at) return null
    return (
      <>
        <Button type="link" size="small" loading={downloadingIds.includes(row.document_id)}
          onClick={() => void onDownload(row)}>원본 다운로드</Button>
        {row.preview_available ? (
          <Button type="link" size="small" href={documentPreviewUrl(row.document_id)}
            target="_blank" rel="noopener noreferrer">미리보기</Button>
        ) : (
          <Tooltip title={previewUnavailableTooltip(row)}>
            <span><Button type="link" size="small" disabled>미리보기</Button></span>
          </Tooltip>
        )}
      </>
    )
  }

  const columns: ColumnsType<DocumentListItem> = [
    {
      title: '문서종류',
      dataIndex: 'document_type_name',
      render: (_, row) => row.document_type_name || row.document_type_code,
    },
    { title: '제목', dataIndex: 'title' },
    {
      title: '버전',
      dataIndex: 'version_no',
      width: 145,
      render: (v: number, row) => (
        <Space direction="vertical" size={0}>
          <Space size={4}>
            <span>v{v}</span>
            {row.is_latest && !row.deleted_at ? <Tag color="blue">최신</Tag> : null}
          </Space>
          <Button type="link" size="small" style={{ paddingInline: 0 }}
            onClick={() => setHistoryGroupId(row.document_group_id)}>
            버전 이력 {inventory.groupCounts.get(row.document_group_id) ?? 0}건
          </Button>
        </Space>
      ),
    },
    {
      title: '파일명',
      dataIndex: 'original_filename',
      ellipsis: true,
      render: (name: string, row) => (
        <span>
          {name}
          <Typography.Text type="secondary" style={{ marginLeft: 8 }}>
            ({formatFileSize(row.file_size)})
          </Typography.Text>
        </span>
      ),
    },
    {
      title: '상태',
      dataIndex: 'processing_status',
      width: 130,
      render: (status: string, row) => {
        const tag = statusTag(status)
        if (status === 'FAILED' && isAdmin && row.processing_error) {
          return <Tooltip title={row.processing_error}>{tag}</Tooltip>
        }
        return tag
      },
    },
    {
      title: '업로드일',
      dataIndex: 'uploaded_at',
      width: 170,
      render: (v: string) => new Date(v).toLocaleString('ko-KR'),
    },
    ...(isAdmin && showDeleted
      ? [
          {
            title: '삭제',
            dataIndex: 'deleted_at',
            width: 90,
            render: (v: string | null | undefined) =>
              v ? <Tag color="error">삭제됨</Tag> : <Tag>활성</Tag>,
          } as ColumnsType<DocumentListItem>[number],
        ]
      : []),
    {
      title: '작업',
      key: 'actions',
      width: 320,
      render: (_, row) => {
        const deleted = Boolean(row.deleted_at)
        return (
          <Space size="small" wrap>
            {renderFileActions(row)}
            {isAdmin && !deleted && row.is_latest ? (
              <Button type="link" size="small" disabled={!canOpenVersion(row)}
                onClick={() => openVersion(row)}>새 버전 등록</Button>
            ) : null}
            {isAdmin && !deleted ? (
              <Button
                type="link"
                size="small"
                danger
                loading={deleteMutation.isPending}
                onClick={() => {
                  Modal.confirm({
                    title: '문서를 삭제할까요?',
                    content: `${row.title || row.original_filename} 문서를 삭제합니다. 삭제된 문서는 기본 목록과 AI 분석 대상에서 제외되지만 원본 데이터는 보존되며 관리자가 복원할 수 있습니다.`,
                    okText: '삭제',
                    okButtonProps: { danger: true },
                    onOk: () => deleteMutation.mutateAsync(row.document_id),
                  })
                }}
              >
                삭제
              </Button>
            ) : null}
            {isAdmin && deleted ? (
              <Button
                type="link"
                size="small"
                loading={restoreMutation.isPending}
                onClick={() => {
                  Modal.confirm({
                    title: '문서를 복원할까요?',
                    content: row.title || row.original_filename,
                    okText: '복원',
                    onOk: () => restoreMutation.mutateAsync(row.document_id),
                  })
                }}
              >
                복원
              </Button>
            ) : null}
          </Space>
        )
      },
    },
  ]

  return (
    <div>
      {modalContext}
      <Space wrap style={{ marginBottom: 12, width: '100%', justifyContent: 'space-between' }}>
        <Typography.Title level={5} style={{ margin: 0 }}>
          문서
        </Typography.Title>
        <Space>
          {isAdmin ? (
            <Space size="small">
              <Typography.Text type="secondary">삭제된 문서 포함</Typography.Text>
              <Switch
                checked={showDeleted}
                onChange={(checked) => {
                  setShowDeleted(checked)
                  setSelectedKeys([])
                  setHistoryGroupId(null)
                  setListFilters((current) => changeDocumentFilters(current, checked ? { view: 'all' } : {}))
                }}
                size="small"
              />
            </Space>
          ) : null}
          {isAdmin ? (
            <Tooltip
              title={
                hasActiveAnalysis
                  ? '이미 진행 중이거나 대기 중인 AI 분석이 있습니다.'
                  : undefined
              }
            >
              <span>
                <Button
                  disabled={!canStartAnalysis}
                  loading={analysisMutation.isPending}
                  onClick={startAnalysis}
                >
                  AI 상세 분석{visibleSelectedKeys.length ? ` (${visibleSelectedKeys.length}건)` : ''}
                </Button>
              </span>
            </Tooltip>
          ) : null}
          {isAdmin ? (
            <Button type="primary" disabled={Boolean(versionTarget) || versionMutation.isPending || uploadBlocked || blockedVersionGroups.length > 0 || uploadMutation.isPending} onClick={() => { if (currentAdmin()) setUploadOpen(true) }}>
              문서 추가
            </Button>
          ) : null}
        </Space>
      </Space>

      <Typography.Paragraph type="secondary" style={{ marginTop: 0 }}>
        문서 등록과 텍스트 추출은 별도 단계입니다. 새로 등록된 문서는 기존 자동 분석 절차를 따르며,
        처리 완료는 AI 분석 또는 프로필 확정 완료를 의미하지 않습니다.
      </Typography.Paragraph>
      {isAdmin && lastRegistration ? (
        <Alert type="info" showIcon closable style={{ marginBottom: 12 }}
          onClose={() => setLastRegistration(null)}
          message={`최근 등록: 신규 ${lastRegistration.newCount}건 · 재사용 ${lastRegistration.reusedCount}건`}
          description={recentProcessing
            ? `처리 대기 ${recentProcessing.uploaded}건 · 처리 중 ${recentProcessing.processing}건 · 처리 완료 ${recentProcessing.ready}건 · 처리 실패 ${recentProcessing.failed}건${recentProcessing.other ? ` · 기타 ${recentProcessing.other}건` : ''}${recentProcessing.unavailable ? ` · 현재 목록 미확인 ${recentProcessing.unavailable}건` : ''}`
            : '등록 결과는 확인됐습니다. 문서 상태 조회 결과를 확인해 주세요.'}
        />
      ) : null}
      {viewerId && docsQuery.isSuccess ? (
        <Space wrap style={{ marginBottom: 12 }}>
          <Typography.Text type="secondary">전체 활성 버전 처리 상태</Typography.Text>
          <Tag>대기 {processing.uploaded}</Tag><Tag color="processing">처리 중 {processing.processing}</Tag>
          <Tag color="success">완료 {processing.ready}</Tag><Tag color="error">실패 {processing.failed}</Tag>
          {processing.other ? <Tag>기타 {processing.other}</Tag> : null}
          {docsQuery.isFetching ? <Typography.Text type="secondary">상태 갱신 중…</Typography.Text> : null}
        </Space>
      ) : null}
      {uploadBlocked ? <Alert type="warning" showIcon style={{ marginBottom: 12 }}
        message="등록 결과가 불확실하여 추가 등록을 잠갔습니다. 기존 등록 여부를 확인한 후 화면을 새로고침해 주세요." /> : null}

      <Space wrap style={{ marginBottom: 12 }}>
        <Select<'latest' | 'all'>
          aria-label="문서 버전 조회 범위"
          value={includeDeleted ? 'all' : listFilters.view}
          disabled={includeDeleted}
          options={[{ value: 'latest', label: '최신 버전' }, { value: 'all', label: '전체 버전' }]}
          onChange={(view) => applyFilters({ view })}
          style={{ width: 130 }}
        />
        <Input
          allowClear
          aria-label="문서 제목 또는 파일명 검색"
          placeholder="문서 제목 또는 파일명 검색"
          value={listFilters.keyword}
          onChange={(event) => applyFilters({ keyword: event.target.value })}
          style={{ width: 250 }}
        />
        <Select
          aria-label="문서 종류"
          value={listFilters.type}
          options={[{ value: '', label: '전체 종류' }, ...typeOptions]}
          onChange={(type) => applyFilters({ type })}
          style={{ minWidth: 140 }}
        />
        <Select
          aria-label="처리 상태"
          value={listFilters.status}
          options={[{ value: '', label: '전체 상태' }, ...DOCUMENT_STATUS_OPTIONS]}
          onChange={(status) => applyFilters({ status })}
          style={{ width: 140 }}
        />
        <Select<'newest' | 'oldest'>
          aria-label="등록일 정렬"
          value={listFilters.sort}
          options={[{ value: 'newest', label: '최근 등록순' }, { value: 'oldest', label: '오래된 등록순' }]}
          onChange={(sort) => applyFilters({ sort })}
          style={{ width: 150 }}
        />
        <Button onClick={() => {
          setSelectedKeys([])
          setListFilters((current) => ({ ...resetDocumentFilters(current), view: includeDeleted ? 'all' : 'latest' }))
        }}>초기화</Button>
        <Button loading={docsQuery.isFetching} onClick={() => void docsQuery.refetch()} disabled={!viewerId}>새로고침</Button>
      </Space>

      {blockedVersionGroups.length > 0 ? (
        <Alert type="warning" showIcon style={{ marginBottom: 12 }}
          message="등록 결과가 불확실한 문서 그룹은 중복 등록 방지를 위해 잠겼습니다. 목록에서 버전 및 처리 상태를 확인한 뒤 화면을 새로고침해 주세요." />
      ) : null}
      {!viewerId ? (
        <Alert type="warning" showIcon message="문서 조회 권한을 확인할 수 없습니다." />
      ) : docsQuery.isError ? (
        <Alert type="error" showIcon
          message={apiErrorMessage(docsQuery.error, '문서 목록을 불러오지 못했습니다.')}
          action={<Button size="small" onClick={() => void docsQuery.refetch()}>다시 조회</Button>}
        />
      ) : (
        <>
          <Space wrap style={{ marginBottom: 8 }}>
            <Typography.Text type="secondary">
              문서 그룹 {inventory.activeGroups}건 · 전체 활성 버전 {inventory.activeVersions}건
              {includeDeleted ? ` · 삭제 버전 ${inventory.deletedVersions}건` : ''}
              {' · '}조회 {documentPage.total}건
            </Typography.Text>
            {isAdmin ? (
              <Typography.Text type="secondary">
                현재 페이지 선택 {visibleSelectedKeys.length}건 · 페이지 또는 조건 변경 시 선택 해제
              </Typography.Text>
            ) : null}
          </Space>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
            {includeDeleted
              ? '삭제된 문서를 포함할 때는 전체 버전을 표시합니다.'
              : listFilters.view === 'latest'
                ? '최신 버전만 표시합니다. 과거 문서의 검색·AI 분석은 전체 버전으로 전환해 주세요.'
                : '전체 버전을 표시합니다. 문서별 버전 이력에서도 과거 원본을 확인할 수 있습니다.'}
          </Typography.Paragraph>
          <Table
            rowKey={(r) => r.document_id}
            loading={docsQuery.isLoading}
            columns={columns}
            dataSource={documentPage.rows}
            pagination={false}
            scroll={{ x: 1220 }}
            locale={{ emptyText: allDocs.length ? '조회 조건에 맞는 문서가 없습니다.' : '등록된 문서가 없습니다.' }}
            rowSelection={
              isAdmin
                ? {
                    selectedRowKeys: visibleSelectedKeys,
                    onChange: (keys) => setSelectedKeys(selectVisibleReadyIds(documentPage.rows, keys)),
                    getCheckboxProps: (row) => ({
                      disabled: row.processing_status !== 'READY' || Boolean(row.deleted_at),
                    }),
                    selections: [
                      {
                        key: 'ready-page',
                        text: '현재 페이지 처리 완료 문서 전체 선택',
                        onSelect: () => setSelectedKeys(readyIds),
                      },
                    ],
                  }
                : undefined
            }
          />
          <Pagination
            current={documentPage.page}
            pageSize={listFilters.pageSize}
            total={documentPage.total}
            showSizeChanger
            pageSizeOptions={DOCUMENT_PAGE_SIZES}
            onChange={(page, pageSize) => {
              setSelectedKeys([])
              setListFilters((current) => changeDocumentPage(current, page, pageSize))
            }}
            style={{ marginTop: 12, justifyContent: 'flex-end' }}
          />
        </>
      )}

      <Drawer
        title="문서 버전 이력"
        width={850}
        open={Boolean(historyGroupId && viewerId)}
        onClose={() => setHistoryGroupId(null)}
        destroyOnHidden
      >
        {docsQuery.isError ? (
          <Alert type="error" showIcon message={apiErrorMessage(docsQuery.error, '버전 이력을 불러오지 못했습니다.')}
            action={<Button size="small" onClick={() => void docsQuery.refetch()}>다시 조회</Button>} />
        ) : (
          <>
            {historyRows[0] ? (
              <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                <Typography.Title level={5}>{historyRows[0].title}</Typography.Title>
                {isAdmin && historyRows.some((row) => row.is_latest && !row.deleted_at) ? (
                  <Button type="primary"
                    disabled={!historyRows.some((row) => canOpenVersion(row))}
                    onClick={() => {
                      const row = historyRows.find((item) => canOpenVersion(item))
                      if (row) openVersion(row)
                    }}>새 버전 등록</Button>
                ) : null}
              </Space>
            ) : null}
            <Typography.Paragraph type="secondary">
              같은 문서 그룹의 버전 {historyRows.length}건입니다. 삭제·복원 또는 AI 분석은 문서 목록에서 수행합니다.
            </Typography.Paragraph>
            <Table<DocumentListItem>
              size="small"
              rowKey={(row) => row.document_id}
              dataSource={historyRows}
              loading={docsQuery.isLoading}
              pagination={historyRows.length > 10 ? { pageSize: 10, showSizeChanger: false } : false}
              locale={{ emptyText: '조회 가능한 버전이 없습니다.' }}
              scroll={{ x: 700 }}
              columns={[
                {
                  title: '버전', dataIndex: 'version_no', width: 90,
                  render: (version: number, row) => (
                    <Space size={4} wrap>
                      v{version}
                      {row.deleted_at ? <Tag color="error">삭제됨</Tag> : row.is_latest ? <Tag color="blue">최신</Tag> : null}
                    </Space>
                  ),
                },
                {
                  title: '원본 파일명', dataIndex: 'original_filename', ellipsis: true,
                  render: (name: string, row) => (
                    <Space direction="vertical" size={0}>
                      <Typography.Text>{name}</Typography.Text>
                      <Typography.Text type="secondary">{formatFileSize(row.file_size)}</Typography.Text>
                    </Space>
                  ),
                },
                { title: '상태', dataIndex: 'processing_status', width: 110, render: (status: string) => statusTag(status) },
                { title: '등록일', dataIndex: 'uploaded_at', width: 170, render: (value: string) => new Date(value).toLocaleString('ko-KR') },
                { title: '원본 확인', key: 'actions', width: 210, render: (_, row) => <Space wrap size={4}>{renderFileActions(row)}</Space> },
              ]}
            />
          </>
        )}
      </Drawer>

      <Modal
        title="새 버전 등록"
        open={Boolean(versionTarget)}
        onCancel={() => { if (!versionBusy.current) resetVersionModal() }}
        onOk={() => void submitVersion()}
        confirmLoading={versionMutation.isPending}
        okText="새 버전 등록"
        cancelText="취소"
        okButtonProps={{ disabled: !canRegisterVersion }}
        cancelButtonProps={{ disabled: versionMutation.isPending }}
        closable={!versionMutation.isPending}
        keyboard={!versionMutation.isPending}
        maskClosable={false}
        destroyOnHidden
        width={600}
      >
        {versionTarget ? (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Alert type="info" showIcon
              message="기존 문서에 새 버전을 추가합니다. 기존 원본은 덮어쓰지 않습니다."
              description="문서 종류와 그룹은 변경되지 않습니다. 버전 번호는 서버에서 결정하며, 동일한 기존 READY 파일은 재사용될 수 있습니다. 새로 등록된 파일은 기존 자동 처리·AI 분석 절차를 따릅니다." />
            <Typography.Text strong>{versionTarget.title}</Typography.Text>
            <Typography.Text type="secondary">
              {versionTarget.document_type_name || versionTarget.document_type_code} · 현재 최신 v{versionTarget.version_no} · {versionTarget.original_filename}
            </Typography.Text>
            <Upload
              maxCount={1}
              multiple={false}
              accept={DOCUMENT_UPLOAD_ACCEPT}
              beforeUpload={() => false}
              disabled={versionMutation.isPending || blockedVersionGroups.includes(versionTarget.document_group_id)}
              fileList={versionFiles}
              onChange={({ fileList: next }) => {
                if (versionBusy.current) return
                setVersionFiles(next.slice(-1))
                setVersionError(null)
              }}
            >
              <Button>새 버전 파일 선택</Button>
            </Upload>
            {versionFiles.length > 0 && documentFileIssue(versionFile) ? <Typography.Text type="danger">{documentFileIssue(versionFile)}</Typography.Text> : null}
            {versionProgress && versionMutation.isPending ? <Alert type="info" showIcon message={uploadProgressLabel(versionProgress)} /> : null}
            {!targetStillListed && !docsQuery.isFetching ? <Alert type="warning" showIcon message="최신 문서 상태가 변경되었습니다. 닫은 뒤 목록에서 다시 선택해 주세요." /> : null}
            {versionError ? <Alert type="error" showIcon message={versionError} /> : null}
          </Space>
        ) : null}
      </Modal>

      <Modal
        title="문서 추가"
        open={uploadOpen}
        onCancel={() => { if (!uploadBusy.current) resetUploadModal() }}
        onOk={() => void submitUpload()}
        confirmLoading={uploadMutation.isPending}
        okText="문서 등록"
        okButtonProps={{ disabled: !canUpload || uploadMutation.isPending }}
        cancelButtonProps={{ disabled: uploadMutation.isPending }}
        closable={!uploadMutation.isPending}
        keyboard={!uploadMutation.isPending}
        maskClosable={false}
        destroyOnHidden
        width={820}
      >
        <Typography.Paragraph type="secondary">
          각 파일은 별도 문서 그룹(v1)으로 등록됩니다. 기존 문서를 갱신하려면 해당 문서의
          새 버전 등록을 이용하세요. 파일마다 문서 종류를 지정한 뒤 한 번에 등록합니다.
        </Typography.Paragraph>
        {docTypesQuery.isError ? <Alert type="error" showIcon style={{ marginBottom: 8 }}
          message={apiErrorMessage(docTypesQuery.error, '문서 종류를 불러오지 못했습니다.')}
          action={<Button size="small" disabled={uploadMutation.isPending} onClick={() => void docTypesQuery.refetch()}>다시 조회</Button>} /> : null}
        <Upload
          multiple
          accept={DOCUMENT_UPLOAD_ACCEPT}
          disabled={uploadMutation.isPending || uploadBlocked}
          beforeUpload={() => false}
          fileList={fileList}
          showUploadList={false}
          onChange={({ fileList: next }) => {
            if (uploadBusy.current) return
            setFileList(next)
            setUploadError(null)
          }}
        >
          <Button style={{ marginBottom: 12 }}>파일 선택</Button>
        </Upload>
        <Typography.Paragraph type="secondary">
          선택 {fileList.length}개 · 총 {formatFileSize(fileList.reduce((sum, file) => sum + (file.originFileObj?.size ?? 0), 0))}
          {' · '}형식·크기·개수의 최종 검증은 서버에서 수행합니다.
        </Typography.Paragraph>
        {uploadProgress && uploadMutation.isPending ? <Alert type="info" showIcon message={uploadProgressLabel(uploadProgress)} /> : null}
        {uploadError ? <Alert type="error" showIcon message={uploadError} style={{ marginBottom: 8 }} /> : null}
        {fileList.length > 0 ? (
          <Table
            size="small"
            pagination={false}
            rowKey={(row) => row.uid}
            dataSource={fileList}
            columns={[
              {
                title: '파일명',
                key: 'name',
                ellipsis: true,
                render: (_, file) => (
                  <Space direction="vertical" size={0}>
                    <Typography.Text>{file.name || file.originFileObj?.name || file.uid}</Typography.Text>
                    <Typography.Text type="secondary">{formatFileSize(file.originFileObj?.size ?? 0)}</Typography.Text>
                    {documentFileIssue(file.originFileObj) ? <Typography.Text type="danger">{documentFileIssue(file.originFileObj)}</Typography.Text> : null}
                  </Space>
                ),
              },
              {
                title: '문서 종류',
                key: 'docType',
                width: 260,
                render: (_, file) => (
                  <Space direction="vertical" size={2} style={{ width: '100%' }}>
                  <Select
                    style={{ width: '100%' }}
                    placeholder="문서 종류 선택"
                    disabled={uploadMutation.isPending || uploadBlocked || !docTypesQuery.isSuccess}
                    options={docTypeOptions}
                    value={fileDocTypes[file.uid]?.documentTypeCode}
                    allowClear
                    loading={docTypesQuery.isLoading}
                    showSearch
                    optionFilterProp="label"
                    onChange={(value) => {
                      if (uploadBusy.current) return
                      setFileDocTypes((prev) => ({
                        ...prev,
                        [file.uid]: {
                          documentTypeCode: value,
                          source: 'manual',
                        },
                      }))
                    }}
                  />
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {fileDocTypes[file.uid]?.source === 'suggested' ? '자동 제안' : fileDocTypes[file.uid]?.source === 'manual' && fileDocTypes[file.uid]?.documentTypeCode ? '직접 선택' : '종류 선택 필요'}
                  </Typography.Text>
                  </Space>
                ),
              },
              {
                title: '',
                key: 'remove',
                width: 64,
                render: (_, file) => (
                  <Button
                    type="link"
                    danger
                    size="small"
                    disabled={uploadMutation.isPending || uploadBlocked}
                    onClick={() => {
                      if (uploadBusy.current) return
                      setFileList((prev) => prev.filter((f) => f.uid !== file.uid))
                    }}
                  >
                    삭제
                  </Button>
                ),
              },
            ]}
          />
        ) : null}
        {filesMissingDocType.length > 0 ? (
          <Typography.Text type="danger" style={{ display: 'block', marginTop: 8 }}>
            문서 종류를 선택하세요:{' '}
            {filesMissingDocType
              .map((f) => f.name || f.originFileObj?.name || f.uid)
              .join(', ')}
          </Typography.Text>
        ) : null}
      </Modal>
    </div>
  )
}
