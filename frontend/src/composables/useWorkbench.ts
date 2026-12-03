import { computed, onMounted, ref, watch, type Ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  makeRequestId,
  moduleMeta,
  runAction as applyAction,
  fetchCrossSummary,
  fetchCrossChain,
  fetchSealingDetail,
  fetchPreparationResume,
} from '@/api/backend-service'
import type { ActionResult, BlockingInfo, EntryRow } from '@/data/types'

// 新封孔模块的指标口径与通用四态模块不同，单独声明。
const SPECIAL_METRICS: Record<string, (rows: EntryRow[]) => number[]> = {
  sealing_preparation: (rows) => [
    rows.length,
    rows.filter((r) => ['待施工', '已退回', '已接收', '待复核'].includes(String(r.status))).length,
    rows.filter((r) => r.status === '已封孔').length,
  ],
  sealing_handover: (rows) => [
    rows.length,
    rows.filter((r) => r.status === '待复核').length,
    rows.filter((r) => r.status === '已确认').length,
  ],
  abnormal_handling: (rows) => [
    rows.length,
    rows.filter((r) => r.status === '待处置').length,
    rows.filter((r) => r.status === '已关闭').length,
  ],
}

export function useWorkbench(moduleKey: Ref<string>) {
  const meta = moduleMeta(moduleKey.value)
  const rows = ref<EntryRow[]>([])
  const total = ref(0)
  const errorMessage = ref('')
  const noticeMessage = ref('')
  const filters = ref<Record<string, string>>({})
  const filterFields = meta.fields.slice(0, 3)
  const showCreate = ref(false)
  const creating = ref(false)
  const createValues = ref<Record<string, string>>({})
  // 同一张登记表单在重试时沿用同一幂等键，重投回到同一份回执。
  const createRequestId = ref('')

  const showCrossFeatures = computed(() =>
    ['borehole_record', 'stratum_layer', 'soil_sample', 'lab_test',
     'in_situ_test', 'bearing_capacity', 'survey_report', 'project_register',
     'profile_section', 'parameter_stat', 'quality_check', 'data_archive']
     .includes(meta.key),
  )

  const crossSummary = ref<any>(null)
  const selectedRow = ref<EntryRow | null>(null)
  const rowCrossChain = ref<any>(null)
  const sealingInfo = ref<any>(null)
  const resumeInfo = ref<any>(null)
  const lastBlocking = ref<BlockingInfo | null>(null)

  const stats = computed(() => {
    const special = SPECIAL_METRICS[meta.key]
    if (special) {
      const [first, second, third] = special(rows.value)
      return [
        { label: meta.metrics[0], value: first },
        { label: meta.metrics[1], value: second },
        { label: meta.metrics[2], value: third },
      ]
    }
    return [
      { label: meta.metrics[0], value: total.value },
      { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
      {
        label: meta.metrics[2],
        value: rows.value.filter(
          (row) => row.status === (meta.statuses.includes('已确认')
            ? '已确认' : meta.statuses[meta.statuses.length - 1])
        ).length,
      },
    ]
  })

  const statusSummary = computed(() =>
    meta.statuses.map((status) => ({
      status,
      count: rows.value.filter((row) => String(row.status) === status).length,
    })),
  )

  const boreholeProgress = computed(() => {
    if (meta.key !== 'borehole_record') return []
    return rows.value.map((row) => {
      const statusIdx = meta.statuses.indexOf(String(row.status))
      const pct = Math.max(statusIdx * 33, 10)
      const colors = ['#9ca3af', '#3b82f6', '#22c55e', '#8b5cf6']
      return {
        id: String(row['钻孔编号'] || ''),
        status: String(row.status || ''),
        depth: String(row['钻孔深度'] || ''),
        pct: Math.min(pct, 100),
        color: colors[statusIdx] || '#9ca3af',
      }
    })
  })

  const stratumVisualData = computed(() => {
    if (meta.key !== 'stratum_layer') return []
    const soilColors: Record<string, string> = {
      '填土': '#d4a574', '粉质粘土': '#c9a96e', '粘土': '#b8860b',
      '砂土': '#f4a460', '卵石': '#808080', '基岩': '#2f4f4f',
      '粉土': '#deb887', '淤泥': '#2e4057', '圆砾': '#a0a0a0',
    }
    return rows.value.map((row) => {
      const depth = parseFloat(String(row['层底深度'] || '0').replace('m', '')) || 10
      const soil = String(row['岩土名称'] || '')
      const color = soilColors[soil] || '#c9a96e'
      return { name: soil, depth: String(row['层底深度'] || ''), height: Math.max(depth * 6, 40), color }
    })
  })

  const testLinkageData = computed(() => {
    if (meta.key !== 'lab_test') return []
    return rows.value.map((row) => ({
      id: String(row['试验编号'] || ''),
      sampleId: String(row['样品编号'] || ''),
      project: String(row['试验项目'] || ''),
      result: String(row['试验结果'] || ''),
      status: String(row.status || ''),
      statusClass:
        String(row.status) === '已报告'
          ? 'done'
          : String(row.status) === '试验中'
            ? 'in-progress'
            : 'pending',
    }))
  })

  function statusBadge(status: string): string {
    const map: Record<string, string> = {
      '待立项': 'badge-pending', '已立项': 'badge-active', '勘察中': 'badge-progress', '已结题': 'badge-done',
      '待开孔': 'badge-pending', '钻进中': 'badge-progress', '已终孔': 'badge-active', '已封孔': 'badge-done',
      '已报告': 'badge-done', '已通过': 'badge-done', '已发布': 'badge-done',
      '已归档': 'badge-done', '已备份': 'badge-done',
      '待施工': 'badge-pending', '已退回': 'badge-pending', '已接收': 'badge-active',
      '待复核': 'badge-pending', '待处置': 'badge-pending', '已关闭': 'badge-done', '已确认': 'badge-done',
    }
    return map[status] || ''
  }

  function resetFilters() {
    filters.value = {}
    void reload()
  }

  async function exportRows() {
    errorMessage.value = ''
    try {
      await downloadEntries(meta.key, filters.value)
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '导出失败'
    }
  }

  function openCreate() {
    if (meta.readonly) {
      // 异常处置等台账由领域动作联动生成，手工登记只会造出第二条处置。
      errorMessage.value = '该模块为联动台账，记录由业务动作自动生成，不支持手工登记'
      return
    }
    createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
    createRequestId.value = makeRequestId(meta.key)
    errorMessage.value = ''
    noticeMessage.value = ''
    showCreate.value = true
  }

  async function submitCreate() {
    creating.value = true
    errorMessage.value = ''
    try {
      const result = await createEntry(meta.key, createValues.value, createRequestId.value)
      if (!result.ok) throw new Error(result.message)
      noticeMessage.value = result.replayed ? '重投已回到同一份登记回执，未重复建档' : ''
      showCreate.value = false
      await reload()
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '登记失败'
    } finally {
      creating.value = false
    }
  }

  async function runAction(action: string, row: EntryRow) {
    errorMessage.value = ''
    noticeMessage.value = ''
    lastBlocking.value = null
    try {
      // 幂等键带上当前状态：响应丢失立即重投（状态未变）回放同一次结果；
      // 后续从新状态再次合法执行时换键，作为一次新动作处理。
      const requestId = `${meta.key}:${row.id}:${action}:${row.status}`
      const result: ActionResult = await applyAction(meta.key, Number(row.id), action, requestId)
      if (result.blocking) {
        lastBlocking.value = result.blocking
        throw new Error(result.blocking.message || result.message)
      }
      if (!result.ok) throw new Error(result.message)
      noticeMessage.value = result.replayed
        ? '响应丢失后的重投：服务端回到同一次已落库结果，未重复处理'
        : ''
      await reload()
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '操作失败'
    }
  }

  async function loadCrossSummary() {
    errorMessage.value = ''
    try {
      crossSummary.value = await fetchCrossSummary(meta.key)
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '链路摘要加载失败'
    }
  }

  async function rowClick(row: EntryRow) {
    selectedRow.value = row
    errorMessage.value = ''
    sealingInfo.value = null
    resumeInfo.value = null
    rowCrossChain.value = null
    try {
      if (meta.key === 'borehole_record') {
        // 钻孔详情的封孔入口：关联本孔实际阻断的观测、准备回执与现场交接。
        sealingInfo.value = await fetchSealingDetail(String(row['钻孔编号']))
        return
      }
      if (meta.key === 'sealing_preparation') {
        // 工长用原准备号恢复：区分原准备恢复与曾被退回需重新核验。
        resumeInfo.value = await fetchPreparationResume(String(row['准备编号']))
        return
      }
      rowCrossChain.value = await fetchCrossChain(meta.key, Number(row.id))
    } catch {
      rowCrossChain.value = null
    }
  }

  let requestNumber = 0
  async function reload() {
    const current = ++requestNumber
    errorMessage.value = ''
    try {
      const payload = await listEntries(meta.key, filters.value)
      if (current !== requestNumber) return
      rows.value = payload.items
      total.value = payload.total
    } catch (error) {
      if (current === requestNumber)
        errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
    }
  }

  onMounted(() => {
    void reload()
    void loadCrossSummary()
  })
  watch(moduleKey, () => {
    void reload()
    void loadCrossSummary()
  })

  return {
    meta,
    rows,
    total,
    errorMessage,
    noticeMessage,
    filters,
    filterFields,
    showCreate,
    creating,
    createValues,
    showCrossFeatures,
    crossSummary,
    selectedRow,
    rowCrossChain,
    sealingInfo,
    resumeInfo,
    lastBlocking,
    stats,
    statusSummary,
    boreholeProgress,
    stratumVisualData,
    testLinkageData,
    statusBadge,
    resetFilters,
    exportRows,
    openCreate,
    submitCreate,
    runAction,
    loadCrossSummary,
    rowClick,
    reload,
  }
}
