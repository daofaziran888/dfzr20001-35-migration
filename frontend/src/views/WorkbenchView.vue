<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <!-- 鲜叶称重升级：采摘待核 / 萎凋待办领用 -->
    <WeighingPanel
      v-if="meta.key === 'picking' || meta.key === 'withering'"
      :mode="meta.key === 'picking' ? 'picking' : 'withering'"
      @changed="reload"
    />

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <!-- 批次追溯链面板 -->
    <div v-if="showTrace && traceBatchNo" class="trace-panel">
      <h4>批次 {{ traceBatchNo }} 追溯链</h4>
      <div v-if="traceLoading">加载中...</div>
      <div v-else-if="traceError" class="error-text">{{ traceError }}</div>
      <div v-else class="trace-chain-inline">
        <div v-for="(node, idx) in traceChain" :key="idx" class="trace-node-inline"
          :class="{ frozen: node.frozen }">
          <div class="node-index">{{ idx + 1 }}</div>
          <div class="node-info">
            <strong>{{ getProcessName(node.module) }}</strong>
            <span>ID:{{ node.entry_id }}</span>
            <span class="node-status-tag" :class="node.status">{{ node.status }}</span>
          </div>
          <div v-if="node.data" class="node-meta">
            <span v-if="node.data['重量快照展示'] || node.data['鲜叶重量'] || node.data['投入重量']">
              重量: {{ node.data['重量快照展示'] || node.data['鲜叶重量'] || node.data['投入重量'] }}
              <template v-if="node.data['重量快照公斤']">（{{ node.data['重量快照公斤'] }}公斤）</template>
            </span>
            <span v-if="node.data['产出重量']">→ 产出: {{ node.data['产出重量'] }}kg</span>
          </div>
          <div v-if="idx < traceChain.length - 1" class="trace-arrow">→</div>
        </div>
      </div>
    </div>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
            <button
              v-if="row['批次号']"
              class="link trace-link"
              type="button"
              @click="viewBatchTrace(String(row['批次号']))"
              title="查看批次追溯">
              批次追溯
            </button>
            <button
              v-if="isProcessModule && row['上游记录ID']"
              class="link upstream-link"
              type="button"
              @click="viewUpstream(row)" title="查看上游工序">
              查看上游
            </button>
            <button
              v-if="meta.key === 'picking'"
              class="link reredeem-link"
              type="button"
              data-testid="re-record-weight"
              @click="openReRecord(row)"
              title="改录新格式重量（公斤/斤）">
              改录重量
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <p v-if="meta.key === 'picking'" class="weight-hint">
          鲜叶称重新格式：填写数值并选择单位，<strong>300 斤将在后端折算为 150 公斤</strong>参与校验与萎凋领用；
          旧设备只填裸数字的登记会进入「单位待核」。
        </p>
        <template v-for="field in createFormFields" :key="field">
          <label v-if="field === '重量单位'" class="create-field">
            <span>{{ field }}</span>
            <select v-model="createValues[field]" :data-testid="`create-${field}`">
              <option value="公斤">公斤</option>
              <option value="斤">斤</option>
              <option value="待核">待核（旧登记无单位）</option>
            </select>
          </label>
          <label v-else class="create-field">
            <span>{{ field }}</span>
            <input v-model="createValues[field]" :data-testid="`create-${field}`"
                   :required="isRequired(field)" />
          </label>
        </template>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 旧草稿改录新格式重量 -->
    <div v-if="reRecordTarget" class="modal-backdrop" data-testid="rerecord-modal">
      <form class="modal" @submit.prevent="submitReRecord">
        <h3>改录鲜叶重量（新格式）</h3>
        <p class="weight-hint">
          采摘记录 #{{ reRecordTarget.id }}。先核对该笔称重状态：
          <strong>{{ reRecordStatus?.message || '查询中…' }}</strong>
        </p>
        <label class="create-field">
          <span>鲜叶重量（数值）</span>
          <input v-model="reRecordForm.鲜叶重量" data-testid="rerecord-weight" required />
        </label>
        <label class="create-field">
          <span>重量单位</span>
          <select v-model="reRecordForm.重量单位" data-testid="rerecord-unit">
            <option value="公斤">公斤</option>
            <option value="斤">斤</option>
          </select>
        </label>
        <p v-if="reRecordMsg" :class="reRecordOk ? 'weighing-ok' : 'error-text'">{{ reRecordMsg }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="reRecordTarget = null">取消</button>
          <button class="btn primary" type="submit" :disabled="reRecording">
            {{ reRecording ? '提交中…' : '确认改录' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import { fetchTraceChain } from '@/api/pipeline-client'
import { fetchWeighingStatus, reRecordWeight } from '@/api/weighing-client'
import WeighingPanel from '@/views/WeighingPanel.vue'
import type { EntryRow } from '@/data/types'
import type { WeighingStatus } from '@/api/weighing-client'

const props = defineProps<{ moduleKey: string }>()
const router = useRouter()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})

// 工序模块判断
const PROCESS_ORDER = ['picking', 'withering', 'fixing', 'rolling', 'fermentation', 'drying',
  'grading', 'blending', 'packing', 'trace_code', 'shipment']
const PROCESS_NAMES: Record<string, string> = {
  picking: '鲜叶采摘', withering: '萎凋', fixing: '杀青',
  rolling: '揉捻', fermentation: '发酵', drying: '干燥',
  grading: '精制分级', blending: '拼配', packing: '包装',
  trace_code: '溯源码段', shipment: '发运交接',
}
const isProcessModule = computed(() => PROCESS_ORDER.includes(meta.key))
// 单位状态/领用状态由后端派生，只在列表展示，不作为登记表单项
const DERIVED_FIELDS = new Set(['单位状态', '领用状态'])
const createFormFields = computed(() => meta.fields.filter((f) => !DERIVED_FIELDS.has(f)))
// 批次追溯
const showTrace = ref(false)
const traceBatchNo = ref('')
const traceChain = ref<any[]>([])
const traceLoading = ref(false)
const traceError = ref('')

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function getProcessName(module: string): string {
  return PROCESS_NAMES[module] || module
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
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  // 采摘称重默认按公斤登记，旧设备可改「斤」或「待核」
  if (meta.key === 'picking') {
    createValues.value['重量单位'] = '公斤'
  }
  errorMessage.value = ''
  showCreate.value = true
}

// 新增的单位/领用状态列由后端在登记流程中维护，表单里不作为必填项
const NON_REQUIRED_FIELDS = new Set(['重量单位', '单位状态', '领用状态', '生效版本', '备注说明'])
function isRequired(field: string): boolean {
  return !NON_REQUIRED_FIELDS.has(field)
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    // 单位状态/领用状态是后端派生字段，登记时不下发，避免被前端空串覆盖
    const payload = Object.fromEntries(
      Object.entries(createValues.value).filter(([key]) => !['单位状态', '领用状态'].includes(key)),
    )
    const result = await createEntry(meta.key, payload)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

// ── 旧草稿改录新格式重量 ──
const reRecordTarget = ref<EntryRow | null>(null)
const reRecordStatus = ref<WeighingStatus | null>(null)
const reRecordForm = ref({ 鲜叶重量: '', 重量单位: '公斤' })
const reRecordMsg = ref('')
const reRecordOk = ref(false)
const reRecording = ref(false)

async function openReRecord(row: EntryRow) {
  reRecordTarget.value = row
  reRecordMsg.value = ''
  reRecordOk.value = false
  reRecordForm.value = { 鲜叶重量: String(row['鲜叶重量'] ?? ''), 重量单位: '公斤' }
  try {
    reRecordStatus.value = await fetchWeighingStatus(Number(row.id))
  } catch (error) {
    reRecordStatus.value = null
    reRecordMsg.value = error instanceof Error ? error.message : '称重状态查询失败'
  }
}

async function submitReRecord() {
  if (!reRecordTarget.value) return
  reRecording.value = true
  reRecordMsg.value = ''
  try {
    const result = await reRecordWeight(
      Number(reRecordTarget.value.id),
      reRecordForm.value.鲜叶重量,
      reRecordForm.value.重量单位,
    )
    reRecordOk.value = result.ok
    reRecordMsg.value = result.message
    reRecordTarget.value = null
    await reload()
  } catch (error) {
    reRecordOk.value = false
    reRecordMsg.value = error instanceof Error ? error.message : '改录失败'
  } finally {
    reRecording.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

async function viewBatchTrace(batchNo: string) {
  traceBatchNo.value = batchNo
  showTrace.value = true
  traceLoading.value = true
  traceError.value = ''
  try {
    const result = await fetchTraceChain(batchNo)
    traceChain.value = (result.chain || []).map((node: any) => ({
      ...node,
      frozen: false,
      status: node.data?.status || '',
    }))
  } catch (err: any) {
    traceError.value = err.message || '追溯链查询失败'
    traceChain.value = []
  } finally {
    traceLoading.value = false
  }
}

function viewUpstream(row: EntryRow) {
  const upstreamModule = row['上游工序']
  const upstreamId = row['上游记录ID']
  if (upstreamModule && upstreamId) {
    void router.push({ name: 'module', params: { moduleKey: String(upstreamModule) } })
  }
}

onMounted(reload)
</script>

<style scoped>
.trace-panel {
  margin-bottom: 12px;
  padding: 12px 16px;
  background: #f3f8ff;
  border-radius: 6px;
  border-left: 3px solid #3498db;
}
.trace-panel h4 {
  margin: 0 0 8px;
  font-size: 14px;
  color: #2c3e50;
}
.trace-chain-inline {
  display: flex;
  align-items: flex-start;
  overflow-x: auto;
  gap: 4px;
  padding: 8px 0;
}
.trace-node-inline {
  flex: 0 0 auto;
  min-width: 130px;
  padding: 8px;
  background: white;
  border-radius: 4px;
  border: 1px solid #ddd;
  font-size: 11px;
}
.trace-node-inline.frozen {
  border-color: #e74c3c;
  background: #fce4ec;
}
.node-index {
  width: 18px;
  height: 18px;
  background: #3498db;
  color: white;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  margin-right: 4px;
}
.node-info strong {
  display: block;
  font-size: 11px;
}
.node-info span {
  display: block;
  color: #7f8c8d;
  font-size: 10px;
}
.node-status-tag {
  padding: 1px 4px;
  border-radius: 2px;
  font-size: 9px;
  display: inline-block;
}
.node-status-tag.已确认 { background: #d4edda; color: #155724; }
.node-status-tag.草稿 { background: #fff3cd; color: #856404; }
.node-status-tag.待确认 { background: #cce5ff; color: #004085; }
.node-status-tag.已撤回 { background: #f8d7da; color: #721c24; }
.node-meta {
  margin-top: 2px;
  font-size: 9px;
  color: #7f8c8d;
}
.trace-arrow {
  color: #3498db;
  font-size: 14px;
  margin: 0 2px;
  padding-top: 8px;
}
.trace-link, .upstream-link {
  color: #27ae60 !important;
  margin-left: 6px;
  padding: 2px 6px;
  font-size: 11px;
  border: 1px solid #27ae60;
  border-radius: 3px;
  text-decoration: none;
  cursor: pointer;
}
.trace-link:hover, .upstream-link:hover {
  background: #27ae60;
  color: white !important;
}
.weight-hint {
  background: #eef6ff;
  border-left: 3px solid #3498db;
  padding: 8px 12px;
  font-size: 12px;
  color: #2c3e50;
  border-radius: 4px;
  line-height: 1.6;
}
.create-field select {
  width: 100%;
  padding: 7px 10px;
  border: 1px solid #ddd;
  border-radius: 4px;
  font-size: 14px;
  box-sizing: border-box;
}
.reredeem-link {
  color: #8e44ad !important;
  margin-left: 6px;
  padding: 2px 6px;
  font-size: 11px;
  border: 1px solid #8e44ad;
  border-radius: 3px;
  cursor: pointer;
}
.reredeem-link:hover {
  background: #8e44ad;
  color: white !important;
}
.weighing-ok {
  color: #1e7e34;
  font-size: 13px;
}
</style>