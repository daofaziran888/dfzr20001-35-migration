<template>
  <section class="weighing-panel">
    <div class="weighing-tabs">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        class="tab-btn"
        :class="{ active: activeTab === tab.key }"
        type="button"
        @click="switchTab(tab.key)"
      >
        {{ tab.label }}
        <span v-if="tab.count > 0" class="tab-count">{{ tab.count }}</span>
      </button>
      <button class="tab-btn refresh" type="button" @click="reload">刷新待办</button>
    </div>

    <div v-if="loading" class="weighing-hint">加载中…</div>
    <div v-else-if="errorMsg" class="weighing-error">{{ errorMsg }}</div>

    <!-- 萎凋工位：待办领用鲜叶 -->
    <table v-else-if="activeTab === 'claimable'" class="data-table weighing-table">
      <thead>
        <tr>
          <th>采摘记录</th>
          <th>批次号</th>
          <th>称重回执号</th>
          <th>生效称重（公斤/斤）</th>
          <th>折算公斤</th>
          <th>格式</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in claimable" :key="item.picking_id">
          <td>#{{ item.picking_id }} {{ item.登记编号 || '' }}</td>
          <td>{{ item.批次号 || '—' }}</td>
          <td>{{ item.称重回执号 || '—' }}</td>
          <td>{{ item.display }}</td>
          <td><strong>{{ item.kg }} 公斤</strong></td>
          <td>{{ item.重量格式版本 === 'v2' ? '新格式' : '旧格式' }}</td>
          <td>
            <button class="btn primary small" type="button" @click="openClaim(item)">
              领用并建萎凋
            </button>
          </td>
        </tr>
        <tr v-if="!claimable.length">
          <td colspan="7" class="empty-state">暂无可领用鲜叶（待登记批次或已领用的称重不在此列）</td>
        </tr>
      </tbody>
    </table>

    <!-- 采摘待核：缺单位的旧登记 -->
    <table v-else class="data-table weighing-table">
      <thead>
        <tr>
          <th>采摘记录</th>
          <th>当前重量原文</th>
          <th>单位状态</th>
          <th>待核原因</th>
          <th>补交原秤单单位</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in pendingChecks" :key="item.id">
          <td>#{{ item.id }} {{ item.采摘人员 || '' }}</td>
          <td>{{ item.鲜叶重量 }}</td>
          <td><span class="tag warn">{{ item.单位状态 }}</span></td>
          <td>{{ item.待核原因 || '旧登记未记原单位' }}</td>
          <td>
            <select v-model="supplementUnitMap[item.id]" class="unit-select">
              <option value="斤">斤</option>
              <option value="公斤">公斤</option>
            </select>
            <button class="btn small" type="button" @click="doSupplement(item.id)">
              补交原秤单
            </button>
          </td>
        </tr>
        <tr v-if="!pendingChecks.length">
          <td colspan="5" class="empty-state">没有单位待核的旧登记</td>
        </tr>
      </tbody>
    </table>

    <!-- 领用弹窗 -->
    <div v-if="claimTarget" class="modal-backdrop">
      <form class="modal" @submit.prevent="doClaim">
        <h3>领用鲜叶并建立萎凋记录</h3>
        <p class="claim-summary">
          采摘记录 #{{ claimTarget.picking_id }}：{{ claimTarget.display }}
          （折算 <strong>{{ claimTarget.kg }} 公斤</strong>，后端按公斤计量）
        </p>
        <label class="create-field">
          <span>摊晾厚度</span>
          <input v-model="claimForm.摊晾厚度" required />
        </label>
        <label class="create-field">
          <span>萎凋时长</span>
          <input v-model="claimForm.萎凋时长" required />
        </label>
        <label class="create-field">
          <span>失水率（1-80%）</span>
          <input v-model="claimForm.失水率" required />
        </label>
        <p v-if="actionMsg" :class="actionOk ? 'weighing-ok' : 'weighing-error'">{{ actionMsg }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="claimTarget = null">取消</button>
          <button class="btn primary" type="submit" :disabled="submitting">
            {{ submitting ? '提交中…' : '确认领用' }}
          </button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  claimLeaves,
  fetchClaimableLeaves,
  fetchPendingUnitChecks,
  supplementUnit,
  type ClaimableLeaf,
  type PendingUnitCheck,
} from '@/api/weighing-client'

const props = defineProps<{ mode: 'withering' | 'picking' }>()
const emit = defineEmits<{ (e: 'changed'): void }>()
const emitChange = () => emit('changed')

const tabDefs = [
  { key: 'claimable', label: '萎凋待办领用' },
  { key: 'pending', label: '采摘待核（补单位）' },
] as const

type TabKey = (typeof tabDefs)[number]['key']
const activeTab = ref<TabKey>(props.mode === 'picking' ? 'pending' : 'claimable')
const claimable = ref<ClaimableLeaf[]>([])
const pendingChecks = ref<PendingUnitCheck[]>([])
const tabs = computed(() => [
  { key: 'claimable' as TabKey, label: '萎凋待办领用', count: claimable.value.length },
  { key: 'pending' as TabKey, label: '采摘待核（补单位）', count: pendingChecks.value.length },
])
const loading = ref(false)
const errorMsg = ref('')
const actionMsg = ref('')
const actionOk = ref(false)
const submitting = ref(false)
const claimTarget = ref<ClaimableLeaf | null>(null)
const claimForm = reactive({ 摊晾厚度: '', 萎凋时长: '', 失水率: '' })
const supplementUnitMap = reactive<Record<number, string>>({})

async function reload() {
  loading.value = true
  errorMsg.value = ''
  try {
    const [leaves, pending] = await Promise.all([
      fetchClaimableLeaves(),
      fetchPendingUnitChecks(),
    ])
    claimable.value = leaves
    pendingChecks.value = pending
    for (const item of pending) {
      if (supplementUnitMap[item.id] === undefined) supplementUnitMap[item.id] = '斤'
    }
  } catch (error) {
    errorMsg.value = error instanceof Error ? error.message : '待办读取失败'
  } finally {
    loading.value = false
  }
}

function switchTab(key: TabKey) {
  activeTab.value = key
}

function openClaim(item: ClaimableLeaf) {
  claimTarget.value = item
  claimForm.摊晾厚度 = ''
  claimForm.萎凋时长 = ''
  claimForm.失水率 = ''
  actionMsg.value = ''
}

async function doClaim() {
  if (!claimTarget.value) return
  submitting.value = true
  actionMsg.value = ''
  try {
    const result = await claimLeaves(claimTarget.value.picking_id, { ...claimForm })
    actionOk.value = result.ok
    actionMsg.value = `${result.message}（萎凋草稿 #${result.entry.id}）`
    claimTarget.value = null
    await reload()
    emitChange()
  } catch (error) {
    actionOk.value = false
    actionMsg.value = error instanceof Error ? error.message : '领用失败'
  } finally {
    submitting.value = false
  }
}

async function doSupplement(pickingId: number) {
  actionMsg.value = ''
  try {
    const result = await supplementUnit(pickingId, supplementUnitMap[pickingId] || '斤')
    actionOk.value = result.ok
    actionMsg.value = result.message
    await reload()
    emitChange()
  } catch (error) {
    actionOk.value = false
    actionMsg.value = error instanceof Error ? error.message : '补交失败'
  }
}

defineExpose({ reload })
onMounted(reload)
</script>

<style scoped>
.weighing-panel {
  margin-bottom: 16px;
  padding: 12px 16px;
  background: #f8fbff;
  border: 1px solid #d6e6f7;
  border-radius: 8px;
}
.weighing-tabs {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 10px;
}
.tab-btn {
  padding: 6px 14px;
  border: 1px solid #bcd4ec;
  background: white;
  border-radius: 16px;
  cursor: pointer;
  font-size: 13px;
}
.tab-btn.active {
  background: #3498db;
  color: white;
  border-color: #3498db;
}
.tab-btn.refresh {
  margin-left: auto;
}
.tab-count {
  margin-left: 4px;
  background: #e74c3c;
  color: white;
  border-radius: 10px;
  padding: 0 7px;
  font-size: 11px;
}
.weighing-table {
  font-size: 12px;
}
.weighing-table th,
.weighing-table td {
  padding: 6px 8px;
}
.btn.small {
  padding: 4px 10px;
  font-size: 12px;
}
.unit-select {
  padding: 4px 6px;
  margin-right: 6px;
}
.tag.warn {
  background: #fff3cd;
  color: #856404;
  padding: 2px 8px;
  border-radius: 10px;
  font-size: 11px;
}
.claim-summary {
  background: #eef6ff;
  padding: 8px 12px;
  border-radius: 6px;
  font-size: 13px;
}
.weighing-hint {
  color: #7f8c8d;
  font-size: 13px;
}
.weighing-error {
  color: #c0392b;
  font-size: 13px;
}
.weighing-ok {
  color: #1e7e34;
  font-size: 13px;
}
.create-field {
  display: block;
  margin-bottom: 10px;
}
.create-field span {
  display: block;
  font-size: 12px;
  color: #7f8c8d;
  margin-bottom: 4px;
}
.create-field input {
  width: 100%;
  padding: 7px 10px;
  border: 1px solid #ddd;
  border-radius: 4px;
  box-sizing: border-box;
}
</style>
