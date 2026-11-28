/** 纯前端数据层的公共类型：与全栈版后端返回的结构保持一致，换回后端时页面不用改。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type Receipt = {
  receipt_id: string
  sequence: number
  module: string
  action: string
  accepted: boolean
  ok: boolean
  code: string
  message: string
  created_at: string
  needs_redo: boolean
  站位编号?: string
  航次编号?: string
  confirmation_receipt_id?: string
  confirmation?: Receipt | null
  confirmation_linked?: boolean
  confirmation_precedes_work?: boolean
  sampling_to_redo?: SamplingRedo[]
  需重办采样?: SamplingRedo[]
  [field: string]: unknown
}

export type SamplingRedo = {
  采样单: number
  样品编号: string
  采样站位: string
  航次编号?: string
  原因: string
  采样回执?: string
}

export type EntryDetail = EntryRow & {
  deployment_receipt?: Receipt | null
  work_receipt?: Receipt | null
  confirmation_evidence?: Receipt | null
  receipts?: Receipt[]
  sampling_to_redo?: SamplingRedo[]
}

export type ActionOptions = {
  requestId?: string
  voyage?: string
  actualTime?: string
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
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
  receipt?: Receipt | null
  code?: string | null
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
