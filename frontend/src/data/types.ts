/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
  // 只读模块（如异常观测处置台账）不提供手工登记入口，记录由领域动作联动生成。
  readonly?: boolean
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type BlockingInfo = {
  type: string
  borehole_id?: string
  preparation_no?: string | null
  message?: string
  [key: string]: unknown
}

export type ActionResult = {
  ok: boolean
  message: string
  entry?: EntryRow | null
  // 动作被关联业务阻断时，带回实际阻断记录与可继续办理的原申请号。
  blocking?: BlockingInfo | null
  // 重投同一请求时服务端回放同一次已落库结果。
  replayed?: boolean
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
