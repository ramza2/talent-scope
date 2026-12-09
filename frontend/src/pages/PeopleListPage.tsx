import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  Alert,
  Button,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  message,
} from 'antd'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import type { ColumnsType } from 'antd/es/table'

import { apiErrorMessage } from '@/api/errors'
import { listCodes } from '@/api/codes'
import {
  GRADE_LABELS,
  PERSON_STATUS_LABELS,
  createPerson,
  formatCareerMonths,
  listPeople,
  type PeopleListItem,
  type PersonStatus,
  type TechnicalGrade,
} from '@/api/people'
import { useAuthMe } from '@/app/auth'
import {
  PROFILE_FRESHNESS_LABELS,
  getProfileFreshness,
  profileFreshnessTagColor,
} from '@/pages/people/profileFreshness'
import {
  PEOPLE_PAGE_SIZES, PEOPLE_SORT_OPTIONS,
  applyPeopleListSearch, changePeopleListPage, changePeopleListSort,
  createPeopleListState, normalizePeopleScroll, parsePeopleListState,
  peopleListOrigin, reconcilePeopleListPage,
  type PeopleListDraft, type PeopleListOwner, type PeopleListRouteState,
  type PeopleListSort,
} from '@/pages/people/peopleListState'

const BASE_STATUS_OPTIONS: Array<{ value: PersonStatus | ''; label: string }> = [
  { value: '', label: '상태 전체' },
  { value: 'ACTIVE', label: PERSON_STATUS_LABELS.ACTIVE },
  { value: 'INACTIVE', label: PERSON_STATUS_LABELS.INACTIVE },
  { value: 'ARCHIVED', label: PERSON_STATUS_LABELS.ARCHIVED },
]

const GRADE_OPTIONS = [
  { value: '', label: '등급 전체' },
  ...Object.entries(GRADE_LABELS).map(([value, label]) => ({
    value,
    label: `${label} (${value})`,
  })),
]

export function PeopleListPage() {
  const { data: me } = useAuthMe()
  return me ? <PeopleListContent key={me.id + ':' + me.role} owner={me} /> : null
}

function PeopleListContent({ owner }: { owner: PeopleListOwner }) {
  const navigate = useNavigate()
  const location = useLocation()
  const navigationType = useNavigationType()
  const queryClient = useQueryClient()
  const isAdmin = owner.role === 'ADMIN'
  const statusOptions = isAdmin
    ? [...BASE_STATUS_OPTIONS, { value: 'DELETED' as const, label: PERSON_STATUS_LABELS.DELETED }]
    : BASE_STATUS_OPTIONS

  // Keep the list's own history entry authoritative; no URL or global storage.
  const state = useMemo(
    () => parsePeopleListState(location.state, owner),
    [location.state, owner],
  )
  const filters = state.applied
  const draft = state.draft
  const pendingScroll = useRef<number | null>(state.scrollY)
  const openingDetail = useRef(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [form] = Form.useForm()

  const persist = useCallback(
    (next: PeopleListRouteState, flushSync = false) =>
      navigate('/people', {
        replace: true,
        preventScrollReset: true,
        flushSync,
        state: { peopleList: next },
      }),
    [navigate],
  )

  const updateDraft = (patch: Partial<PeopleListDraft>) => {
    pendingScroll.current = null
    void persist({
      ...state,
      draft: { ...draft, ...patch },
      scrollY: normalizePeopleScroll(window.scrollY),
    }, true)
  }

  const applyState = (next: PeopleListRouteState) => {
    if (next === state) return
    pendingScroll.current = null
    void persist(next, true)
    window.scrollTo(0, 0)
  }

  // Preserve query invalidation via the existing ['people'] prefix while
  // isolating list results for different authenticated users / roles.
  const queryKey = ['people', 'list', owner.id, owner.role, filters] as const
  const { data, isLoading, isFetching, isError, error, refetch } = useQuery({
    queryKey,
    queryFn: () => listPeople({
      q: filters.q || undefined,
      status: filters.status || undefined,
      grade: filters.grade || undefined,
      job_codes: filters.job_codes || undefined,
      tech_codes: filters.tech_codes || undefined,
      exp_codes: filters.exp_codes || undefined,
      affiliation: filters.affiliation || undefined,
      sort: filters.sort,
      page: filters.page,
      page_size: filters.page_size,
    }),
    refetchOnMount: 'always',
  })

  const hasCurrentResult = Boolean(
    data && !isFetching && !isError &&
    data.meta.page === filters.page && data.meta.page_size === filters.page_size,
  )
  const reconciled = hasCurrentResult && data
    ? reconcilePeopleListPage(state, data.meta.total) : state

  useEffect(() => {
    if (reconciled !== state) void persist(reconciled)
  }, [reconciled, state, persist])

  // A PUSH or POP to the list may reuse the same route component.
  // REPLACE writes our current state without scheduling another restoration.
  useLayoutEffect(() => {
    if (navigationType !== 'REPLACE') pendingScroll.current = state.scrollY
  }, [location.key, navigationType, state.scrollY])

  useLayoutEffect(() => {
    if (!hasCurrentResult || reconciled !== state || pendingScroll.current === null) return
    const requested = pendingScroll.current
    const frame = window.requestAnimationFrame(() => {
      if (pendingScroll.current !== requested) return
      pendingScroll.current = null
      const maxY = Math.max(0, document.documentElement.scrollHeight - window.innerHeight)
      window.scrollTo(0, Math.min(requested, maxY))
    })
    return () => window.cancelAnimationFrame(frame)
  }, [hasCurrentResult, reconciled, state, location.key])

  const openDetail = async (personId: string) => {
    if (openingDetail.current) return
    openingDetail.current = true
    try {
      pendingScroll.current = null
      await persist({ ...state, scrollY: normalizePeopleScroll(window.scrollY) }, true)
      await navigate('/people/' + personId, { state: peopleListOrigin(owner) })
    } finally {
      openingDetail.current = false
    }
  }

  const jobOptionsQuery = useQuery({
    queryKey: ['codes', 'JOB', 'people-filter'],
    queryFn: () => listCodes({ type: 'JOB', active: true }),
  })
  const techOptionsQuery = useQuery({
    queryKey: ['codes', 'TECH', 'people-filter'],
    queryFn: () => listCodes({ type: 'TECH', active: true }),
  })
  const expOptionsQuery = useQuery({
    queryKey: ['codes', 'EXP', 'people-filter'],
    queryFn: () => listCodes({ type: 'EXP', active: true }),
  })

  const createMutation = useMutation({
    mutationFn: createPerson,
    onSuccess: async (res) => {
      message.success('인력이 등록되었습니다.')
      setCreateOpen(false)
      form.resetFields()
      await queryClient.invalidateQueries({ queryKey: ['people'] })
      await openDetail(res.data.id)
    },
    onError: (error) => message.error(apiErrorMessage(error, '인력 등록에 실패했습니다.')),
  })

  const columns: ColumnsType<PeopleListItem> = useMemo(
    () => [
      { title: '이름', dataIndex: 'name', key: 'name', width: 120 },
      {
        title: '주직무',
        key: 'primary_job',
        width: 140,
        render: (_, row) => row.primary_job?.name || '—',
      },
      {
        title: '기술등급',
        dataIndex: 'technical_grade',
        key: 'technical_grade',
        width: 100,
        render: (g?: TechnicalGrade | null) => (g ? GRADE_LABELS[g] : '—'),
      },
      {
        title: '경력',
        dataIndex: 'career_confirmed_months',
        key: 'career',
        width: 110,
        render: formatCareerMonths,
      },
      {
        title: '대표기술',
        key: 'skills',
        ellipsis: true,
        render: (_, row) => row.skills.map((s) => s.name).join(', ') || '—',
      },
      {
        title: '전문분야',
        key: 'expertise',
        ellipsis: true,
        render: (_, row) => row.expertise.map((s) => s.name).join(', ') || '—',
      },
      {
        title: '소속',
        dataIndex: 'affiliation_company',
        key: 'affiliation_company',
        width: 140,
        render: (v?: string | null) => v || '—',
      },
      {
        title: '상태',
        dataIndex: 'status',
        key: 'status',
        width: 110,
        render: (status: PersonStatus) =>
          status === 'DELETED' ? (
            <Tag color="error">{PERSON_STATUS_LABELS.DELETED}</Tag>
          ) : (
            <Tag>{PERSON_STATUS_LABELS[status] ?? status}</Tag>
          ),
      },
      {
        title: '최신성',
        key: 'freshness',
        width: 100,
        render: (_, row) => {
          const freshness = getProfileFreshness(row.profile_updated_at)
          return (
            <Tag color={profileFreshnessTagColor(freshness)}>
              {PROFILE_FRESHNESS_LABELS[freshness]}
            </Tag>
          )
        },
      },
      {
        title: '최근갱신',
        dataIndex: 'profile_updated_at',
        key: 'profile_updated_at',
        width: 170,
        render: (v?: string | null) => (v ? new Date(v).toLocaleString() : '—'),
      },
    ],
    [],
  )

  const applySearch = () => applyState(applyPeopleListSearch(state))

  return (
    <div>
      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 16 }}>
        <div>
          <Typography.Title level={3} style={{ margin: 0 }}>
            인력 목록
          </Typography.Title>
          <Typography.Text type="secondary">관리용 목록 · AI 검색은 통합검색 메뉴 사용</Typography.Text>
        </div>
        {isAdmin ? (
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
            직접 등록
          </Button>
        ) : null}
      </Space>

      <Space wrap style={{ marginBottom: 16 }}>
        <Input
          placeholder="이름/키워드"
          allowClear
          style={{ width: 180 }}
          value={draft.q}
          onChange={(e) => updateDraft({ q: e.target.value })}
          onPressEnter={applySearch}
        />
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          placeholder="직무"
          style={{ width: 180 }}
          value={draft.job_codes || undefined}
          onChange={(v) => updateDraft({ job_codes: v || '' })}
          options={(jobOptionsQuery.data?.data ?? []).map((c) => ({
            value: c.code,
            label: c.name,
          }))}
        />
        <Select
          style={{ width: 150 }}
          value={draft.grade}
          onChange={(v) => updateDraft({ grade: v })}
          options={GRADE_OPTIONS}
        />
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          placeholder="기술"
          style={{ width: 180 }}
          value={draft.tech_codes || undefined}
          onChange={(v) => updateDraft({ tech_codes: v || '' })}
          options={(techOptionsQuery.data?.data ?? []).map((c) => ({
            value: c.code,
            label: c.name,
          }))}
        />
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          placeholder="전문분야"
          style={{ width: 180 }}
          value={draft.exp_codes || undefined}
          onChange={(v) => updateDraft({ exp_codes: v || '' })}
          options={(expOptionsQuery.data?.data ?? []).map((c) => ({
            value: c.code,
            label: c.name,
          }))}
        />
        <Input
          placeholder="소속"
          allowClear
          style={{ width: 140 }}
          value={draft.affiliation}
          onChange={(e) => updateDraft({ affiliation: e.target.value })}
        />
        <Select
          style={{ width: 140 }}
          value={draft.status}
          onChange={(v) => updateDraft({ status: v })}
          options={statusOptions}
        />
        <Button type="primary" icon={<ReloadOutlined />} loading={isFetching} onClick={applySearch}>
          검색
        </Button>
        <Button
          onClick={() => applyState(createPeopleListState(owner))}
        >
          초기화
        </Button>
      </Space>

      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 12 }}>
        <Typography.Text>
          {data && !isError ? '검색결과 ' + data.meta.total.toLocaleString() + '명' : '검색결과 —'}
        </Typography.Text>
        <Space>
          <Typography.Text type="secondary">정렬</Typography.Text>
          <Select<PeopleListSort>
            aria-label="인력 목록 정렬"
            style={{ width: 160 }}
            value={filters.sort}
            options={PEOPLE_SORT_OPTIONS}
            onChange={(sort) => applyState(changePeopleListSort(state, sort))}
          />
        </Space>
      </Space>
      {isError && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          title={apiErrorMessage(error, '인력 목록을 조회하지 못했습니다.')}
          action={<Button size="small" onClick={() => void refetch()}>다시 시도</Button>}
        />
      )}

      <Table
        rowKey="id"
        loading={isLoading}
        columns={columns}
        dataSource={isError ? [] : data?.data ?? []}
        onRow={(row) => ({
          onClick: () => { void openDetail(row.id) },
          style: { cursor: 'pointer' },
        })}
        pagination={{
          current: filters.page,
          pageSize: filters.page_size,
          total: isError ? 0 : data?.meta.total ?? 0,
          showSizeChanger: true,
          pageSizeOptions: [...PEOPLE_PAGE_SIZES],
          onChange: (page, pageSize) => applyState(changePeopleListPage(state, page, pageSize)),
        }}
      />

      <Modal
        title="인력 직접 등록"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnHidden
        width={640}
      >
        <Typography.Paragraph type="secondary">
          문서 없는 Confirmed Profile 수기 등록입니다. 문서 기반 신규 등록은 「신규 인력 등록」
          메뉴를 사용하세요.
        </Typography.Paragraph>
        <Form
          form={form}
          layout="vertical"
          onFinish={(values) => createMutation.mutate(values)}
        >
          <Form.Item name="name" label="이름" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="birth_year" label="출생연도">
            <InputNumber style={{ width: '100%' }} min={1900} max={2100} />
          </Form.Item>
          <Form.Item name="phone" label="전화번호">
            <Input />
          </Form.Item>
          <Form.Item name="email" label="이메일">
            <Input />
          </Form.Item>
          <Form.Item name="address_region" label="지역(시/도)">
            <Input />
          </Form.Item>
          <Form.Item name="affiliation_company" label="소속회사">
            <Input />
          </Form.Item>
          <Form.Item name="department" label="부서">
            <Input />
          </Form.Item>
          <Form.Item name="current_title" label="직함">
            <Input />
          </Form.Item>
          <Form.Item name="employment_type" label="고용형태">
            <Input />
          </Form.Item>
          <Form.Item name="technical_grade" label="기술등급">
            <Select
              allowClear
              options={Object.entries(GRADE_LABELS).map(([value, label]) => ({
                value,
                label: `${label} (${value})`,
              }))}
            />
          </Form.Item>
          <Form.Item name="career_confirmed_months" label="확정 경력(개월)">
            <InputNumber style={{ width: '100%' }} min={0} />
          </Form.Item>
          <Form.Item name="profile_summary" label="Profile Summary">
            <Input.TextArea rows={3} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}
