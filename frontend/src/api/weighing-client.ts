/** 鲜叶称重升级 API：萎凋待办领用、采摘待核补交、称重状态查询。 */
import { fetchJson, request } from './client'

const API = '/api/weighing'

export interface ClaimableLeaf {
  picking_id: number
  登记编号?: string
  批次号?: string
  采摘日期?: string
  采摘人员?: string
  kg: number
  display: string
  称重回执号?: string
  重量格式版本?: string
}

export interface PendingUnitCheck {
  id: number
  鲜叶重量?: string
  重量单位?: string
  单位状态?: string
  待核原因?: string
  采摘日期?: string
  采摘人员?: string
  [field: string]: string | number | boolean | undefined
}

export interface WeighingStatus {
  picking_id: number
  key: string
  status: string
  unit_status: string
  effective: boolean
  effective_picking_id: number | null
  is_effective_record: boolean
  is_supplement: boolean
  claimed: boolean
  claimed_by: number | null
  kg_snapshot: number
  display: string
  receipt_queryable: boolean
  message: string
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    throw new Error(payload.detail || payload.message || '操作失败')
  }
  return (await response.json()) as T
}

export async function fetchClaimableLeaves(): Promise<ClaimableLeaf[]> {
  const data = await fetchJson<{ ok: boolean; items: ClaimableLeaf[] }>(`${API}/claimable`)
  return data.items
}

export async function fetchPendingUnitChecks(): Promise<PendingUnitCheck[]> {
  const data = await fetchJson<{ ok: boolean; items: PendingUnitCheck[] }>(
    `${API}/pending-unit-checks`,
  )
  return data.items
}

export async function claimLeaves(
  pickingId: number,
  values: Record<string, string>,
): Promise<{ ok: boolean; message: string; entry: Record<string, any> }> {
  return postJson(`${API}/withering/claim/${pickingId}`, { values })
}

export async function supplementUnit(
  pickingId: number,
  weightUnit: string,
  weightValue?: string,
): Promise<{ ok: boolean; message: string; entry: Record<string, any> }> {
  return postJson(`${API}/picking/${pickingId}/supplement-unit`, {
    weight_unit: weightUnit,
    weight_value: weightValue ?? null,
  })
}

export async function fetchWeighingStatus(pickingId: number): Promise<WeighingStatus> {
  const data = await fetchJson<{ ok: boolean; detail: WeighingStatus }>(
    `${API}/picking/${pickingId}/status`,
  )
  return data.detail
}

export async function reRecordWeight(
  pickingId: number,
  weight: string,
  weightUnit: string,
): Promise<{ ok: boolean; message: string; entry: Record<string, any> }> {
  return postJson(`${API}/picking/${pickingId}/re-record-weight`, {
    鲜叶重量: weight,
    重量单位: weightUnit,
  })
}
