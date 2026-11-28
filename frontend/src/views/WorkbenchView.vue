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

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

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
            <button v-for="action in meta.actions" :key="action" class="link" type="button"
              :data-testid="`action-${row.id}-${action}`" @click="runAction(action, row)">{{ action }}</button>
            <button v-if="detailEnabled" class="link" type="button"
              :data-testid="`detail-${row.id}`" @click="openDetail(row)">详情</button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">暂无{{ meta.name }}数据，可先登记{{ meta.entity }}</td>
        </tr>
      </tbody>
    </table>

    <p v-if="lastReceipt" class="receipt-line" data-testid="last-receipt">
      <span>回执 {{ lastReceipt.receipt_id }}</span>
      <span>{{ lastReceipt.code }}</span>
      <span v-if="lastReceipt.confirmation_receipt_id">确认依据 {{ lastReceipt.confirmation_receipt_id }}</span>
      <span v-if="lastReceipt.action === '开始作业'">
        接续确认：{{ lastReceipt.confirmation_linked ? '是' : '否' }}
      </span>
    </p>

    <div v-if="detailRow" class="modal-backdrop" data-testid="detail-modal">
      <section class="modal detail-modal">
        <header class="detail-head">
          <h3>{{ meta.name }}详情 · {{ detailRow.id }}</h3>
          <button class="btn ghost" type="button" data-testid="close-detail" @click="detailRow = null">关闭</button>
        </header>

        <dl class="detail-grid">
          <template v-for="field in meta.fields" :key="field">
            <dt>{{ field }}</dt>
            <dd>{{ detailRow[field] ?? '—' }}</dd>
          </template>
          <dt>当前状态</dt>
          <dd>{{ detailRow.status }}</dd>
        </dl>

        <template v-if="isStationDeploy">
          <section class="evidence">
            <h4>开工作业回执</h4>
            <p v-if="!stationDetail?.work_receipt" class="muted">尚未开工，没有开工作业回执。</p>
            <template v-else>
              <p data-testid="work-receipt-id">回执号：{{ stationDetail.work_receipt.receipt_id }}</p>
              <p>实际作业时间：{{ stationDetail.work_receipt['实际作业时间'] ?? '—' }}</p>
              <p>接续确认：{{ stationDetail.work_receipt.confirmation_linked ? '是' : '否' }}</p>
              <p data-testid="evidence-receipt-id">
                确认依据：{{ stationDetail.confirmation_evidence?.receipt_id ?? '—' }}
                <template v-if="stationDetail.confirmation_evidence">
                  （{{ stationDetail.confirmation_evidence.created_at }} 确认，
                  {{ stationDetail.confirmation_evidence['航次编号'] ?? '未标航次' }}）
                </template>
              </p>
            </template>
          </section>

          <section class="evidence">
            <h4>需重办的采样</h4>
            <p v-if="!stationDetail?.sampling_to_redo?.length" class="muted">没有需重办的采样。</p>
            <ul v-else data-testid="sampling-redo">
              <li v-for="item in stationDetail.sampling_to_redo" :key="item.采样单">
                采样单 {{ item.采样单 }} · {{ item.样品编号 }} · {{ item.原因 }}
              </li>
            </ul>
          </section>
        </template>

        <section class="evidence">
          <h4>动作回执</h4>
          <p v-if="!stationDetail?.receipts?.length" class="muted">暂无回执。</p>
          <table v-else class="data-table">
            <thead>
              <tr><th>回执号</th><th>动作</th><th>结果</th><th>说明</th><th>时间</th></tr>
            </thead>
            <tbody>
              <tr v-for="item in stationDetail?.receipts ?? []" :key="item.receipt_id">
                <td>{{ item.receipt_id }}</td>
                <td>{{ item.action }}</td>
                <td>{{ item.accepted ? '受理' : '拒绝' }}（{{ item.code }}）</td>
                <td>{{ item.message }}</td>
                <td>{{ item.created_at }}</td>
              </tr>
            </tbody>
          </table>
        </section>
      </section>
    </div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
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
import {
  createEntry,
  downloadEntries,
  fetchEntryDetail,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import type { EntryDetail, EntryRow, Receipt } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const lastReceipt = ref<Receipt | null>(null)
const detailRow = ref<EntryRow | null>(null)
const stationDetail = ref<EntryDetail | null>(null)
const detailEnabled = true
const isStationDeploy = computed(() => meta.key === 'station_deploy')

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((r) => r.status === meta.statuses[1]).length },
  { label: meta.metrics[2], value: rows.value.filter((r) => r.status === meta.statuses[meta.statuses.length - 1]).length },
])

const statusSummary = computed(() =>
  meta.statuses.map((s) => ({ status: s, count: rows.value.filter((r) => String(r.status) === s).length })),
)

function resetFilters() { filters.value = {}; void reload() }

async function exportRows() {
  errorMessage.value = ''
  try { await downloadEntries(meta.key, filters.value) }
  catch (e) { errorMessage.value = e instanceof Error ? e.message : '导出失败' }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((f) => [f, '']))
  errorMessage.value = ''; showCreate.value = true
}

async function submitCreate() {
  creating.value = true; errorMessage.value = ''
  try {
    const r = await createEntry(meta.key, createValues.value)
    if (!r.ok) throw new Error(r.message)
    showCreate.value = false; await reload()
  } catch (e) { errorMessage.value = e instanceof Error ? e.message : '登记失败' }
  finally { creating.value = false }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const r = await applyAction(meta.key, Number(row.id), action, {
      // 一次点击 = 一个稳定请求号；网络重试时沿用同一个号，服务端据此保持幂等。
      requestId: `${meta.key}-${row.id}-${action}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      voyage: String(row['航次编号'] ?? ''),
      actualTime: action === '开始作业' ? new Date().toISOString() : undefined,
    })
    lastReceipt.value = r.receipt ?? null
    if (!r.ok) throw new Error(r.message)
    await reload()
    if (detailRow.value && Number(detailRow.value.id) === Number(row.id)) await openDetail(row)
  } catch (e) { errorMessage.value = e instanceof Error ? e.message : '操作失败' }
}

async function openDetail(row: EntryRow) {
  errorMessage.value = ''
  try {
    detailRow.value = row
    stationDetail.value = await fetchEntryDetail(meta.key, Number(row.id))
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '详情读取失败'
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items; total.value = payload.total
  } catch (e) { errorMessage.value = e instanceof Error ? e.message : '业务列表读取失败' }
}

onMounted(reload)
</script>

<style scoped>
.modal-backdrop { position:fixed; inset:0; background:rgba(0,0,0,.35); display:flex; align-items:center; justify-content:center; z-index:100; }
.modal { background:#fff; border-radius:8px; padding:24px; width:480px; max-height:80vh; overflow-y:auto; }
.create-field { display:flex; flex-direction:column; gap:4px; margin-bottom:12px; }
.create-field span { font-size:13px; color:var(--text-secondary,#4a5568); }
.create-field input { padding:6px 8px; border:1px solid var(--border-color,#e2e8f0); border-radius:4px; font-size:13px; }
.receipt-line { display:flex; gap:14px; flex-wrap:wrap; margin:0 0 10px; padding:8px 10px; background:#f1f5f9; border:1px solid #e2e8f0; border-radius:6px; font-size:12px; color:#334155; }
.detail-modal { width:min(760px,100%); }
.detail-head { display:flex; justify-content:space-between; align-items:center; }
.detail-grid { display:grid; grid-template-columns:140px 1fr; gap:6px 12px; margin:12px 0; }
.detail-grid dt { color:var(--muted); font-size:12px; }
.detail-grid dd { margin:0; font-size:13px; }
.evidence { border-top:1px solid var(--border); padding-top:10px; margin-top:10px; }
.evidence h4 { margin:0 0 8px; font-size:14px; }
.evidence p { margin:4px 0; font-size:13px; }
.muted { color:var(--muted); }
</style>