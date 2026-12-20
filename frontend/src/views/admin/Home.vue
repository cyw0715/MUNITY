<template>
  <div class="home-page animate-fade-in">
    <el-alert v-if="backupWarning" type="warning" :title="backupWarning" :closable="false" />
    <!-- 统计卡片 -->
    <div class="stat-grid">
      <div class="stat-card" @click="$router.push('/admin/committees')">
        <div class="stat-icon" style="background: linear-gradient(135deg, #5b92e5, #3d7ed9)">
          <el-icon :size="22"><OfficeBuilding /></el-icon>
        </div>
        <div class="stat-body">
          <div class="stat-value">{{ stats.committees }}</div>
          <div class="stat-label">委员会</div>
        </div>
      </div>
      <div class="stat-card" @click="$router.push('/admin/staff')">
        <div class="stat-icon" style="background: linear-gradient(135deg, #e84393, #d6336c)">
          <el-icon :size="22"><User /></el-icon>
        </div>
        <div class="stat-body">
          <div class="stat-value">{{ stats.staff }}</div>
          <div class="stat-label">学团成员</div>
        </div>
      </div>
    </div>

    <!-- 运维操作 -->
    <el-card class="ops-card">
      <template #header>
        <div class="card-header">
          <span class="card-title">
            <el-icon><Refresh /></el-icon>
            运维操作
          </span>
        </div>
      </template>
      <div class="ops-row">
        <div class="ops-info">
          <div class="ops-name">强制所有人刷新</div>
          <div class="ops-desc">
            通知所有在线用户重新加载页面，用于前端发布新版本后统一生效。
            仅对当前在线（WebSocket 已连接）的人生效，正在填写的内容会丢失。
          </div>
        </div>
        <el-button type="warning" :loading="forceReloading" @click="handleForceReload">强制刷新</el-button>
      </div>
    </el-card>

    <!-- 服务器资源监控看板 -->
    <el-card class="monitor-card">
      <template #header>
        <div class="card-header">
          <span class="card-title">
            <el-icon><Monitor /></el-icon>
            服务器资源监控
          </span>
          <div class="monitor-controls">
            <span v-if="scope === 'realtime'" class="live-badge" :class="{ offline: !wsConnected }">
              <i class="live-dot" />{{ wsConnected ? '实时' : '重连中' }}
            </span>
            <el-radio-group v-model="scope" size="small" @change="handleScopeChange">
              <el-radio-button value="realtime">实时</el-radio-button>
              <el-radio-button value="1m">最近1分钟</el-radio-button>
              <el-radio-button value="24h">过去24小时</el-radio-button>
            </el-radio-group>
            <el-tooltip content="刷新" placement="bottom">
              <el-button :icon="Refresh" circle size="small" text @click="fetchMonitor" />
            </el-tooltip>
          </div>
        </div>
      </template>

      <div class="monitor-grid">
        <!-- CPU -->
        <div class="gauge-card">
          <div class="gauge-header">
            <span class="gauge-label">CPU</span>
            <span class="gauge-value" :style="{ color: cpuColor }">{{ monitorData.current?.cpu_percent ?? '—' }}%</span>
          </div>
          <div class="gauge-bar">
            <div class="gauge-track">
              <div class="gauge-fill" :style="{ width: (monitorData.current?.cpu_percent ?? 0) + '%', background: cpuGradient }" />
            </div>
          </div>
          <div v-if="scope === '24h' && chartData.cpu.length" class="sparkline">
            <svg :viewBox="`0 0 ${chartWidth} ${chartHeight}`" preserveAspectRatio="none" class="sparkline-svg">
              <defs>
                <linearGradient id="cpu-grad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stop-color="#5b92e5" stop-opacity="0.3" />
                  <stop offset="100%" stop-color="#5b92e5" stop-opacity="0.02" />
                </linearGradient>
              </defs>
              <path :d="cpuPath" fill="none" stroke="#5b92e5" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
              <path :d="cpuAreaPath" fill="url(#cpu-grad)" />
            </svg>
          </div>
        </div>

        <!-- 内存 -->
        <div class="gauge-card">
          <div class="gauge-header">
            <span class="gauge-label">内存</span>
            <span class="gauge-value" :style="{ color: memColor }">{{ monitorData.current?.mem_percent ?? '—' }}%</span>
          </div>
          <div class="gauge-bar">
            <div class="gauge-track">
              <div class="gauge-fill" :style="{ width: (monitorData.current?.mem_percent ?? 0) + '%', background: memGradient }" />
            </div>
          </div>
          <div class="mem-detail">
            <span>{{ formatBytes(monitorData.current?.mem_used ?? 0) }}</span>
            <span class="mem-divider">/</span>
            <span>{{ formatBytes(monitorData.current?.mem_total ?? 0) }}</span>
          </div>
          <div v-if="scope === '24h' && chartData.mem.length" class="sparkline">
            <svg :viewBox="`0 0 ${chartWidth} ${chartHeight}`" preserveAspectRatio="none" class="sparkline-svg">
              <defs>
                <linearGradient id="mem-grad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stop-color="#e84393" stop-opacity="0.3" />
                  <stop offset="100%" stop-color="#e84393" stop-opacity="0.02" />
                </linearGradient>
              </defs>
              <path :d="memPath" fill="none" stroke="#e84393" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
              <path :d="memAreaPath" fill="url(#mem-grad)" />
            </svg>
          </div>
          <div v-if="scope === '1m'" class="mem-detail">
            <span class="mem-hint">每60秒自动采集</span>
          </div>
        </div>

        <!-- 磁盘 -->
        <div class="gauge-card">
          <div class="gauge-header">
            <span class="gauge-label">磁盘</span>
            <span class="gauge-value" :style="{ color: diskColor }">{{ monitorData.current?.disk_percent ?? '—' }}%</span>
          </div>
          <div class="gauge-bar">
            <div class="gauge-track">
              <div class="gauge-fill" :style="{ width: (monitorData.current?.disk_percent ?? 0) + '%', background: diskGradient }" />
            </div>
          </div>
          <div class="mem-detail">
            <span>{{ formatBytes(monitorData.current?.disk_used ?? 0) }}</span>
            <span class="mem-divider">/</span>
            <span>{{ formatBytes(monitorData.current?.disk_total ?? 0) }}</span>
          </div>
        </div>
      </div>

      <!-- 实时滚动图表 -->
      <div v-if="scope === 'realtime'" class="realtime-panel">
        <div class="realtime-header">
          <span class="realtime-title">实时趋势（最近 2 分钟）</span>
          <span class="realtime-meta">
            每 {{ realtimeInterval }} 秒推送 · 已采集 {{ realtimeSeries.length }} 个采样点
          </span>
        </div>
        <div class="realtime-chart">
          <svg :viewBox="`0 0 ${chartWidth} ${chartHeight}`" preserveAspectRatio="none" class="sparkline-svg">
            <defs>
              <linearGradient id="rt-cpu-grad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stop-color="#5b92e5" stop-opacity="0.35" />
                <stop offset="100%" stop-color="#5b92e5" stop-opacity="0.02" />
              </linearGradient>
              <linearGradient id="rt-mem-grad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stop-color="#e84393" stop-opacity="0.35" />
                <stop offset="100%" stop-color="#e84393" stop-opacity="0.02" />
              </linearGradient>
            </defs>
            <path :d="rtCpuAreaPath" fill="url(#rt-cpu-grad)" />
            <path :d="rtMemAreaPath" fill="url(#rt-mem-grad)" />
            <path :d="rtCpuPath" fill="none" stroke="#5b92e5" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
            <path :d="rtMemPath" fill="none" stroke="#e84393" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </div>
        <div class="realtime-legend">
          <span><i class="legend-dot" style="background:#5b92e5" />CPU</span>
          <span><i class="legend-dot" style="background:#e84393" />内存</span>
        </div>
      </div>
    </el-card>

    <!-- 快捷操作 -->
    <el-card class="quick-card">
      <template #header>
        <div class="card-header">
          <span>快捷操作</span>
        </div>
      </template>
      <div class="quick-actions">
        <el-button type="primary" size="large" @click="$router.push('/admin/committees')">
          <el-icon><Plus /></el-icon>管理委员会
        </el-button>
        <el-button size="large" @click="$router.push('/admin/staff')">
          <el-icon><Plus /></el-icon>管理学团
        </el-button>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ElAlert } from 'element-plus'
import {
  ElButton, ElCard, ElIcon, ElMessage, ElMessageBox,
  ElRadioButton, ElRadioGroup, ElTooltip
} from 'element-plus'
import { ref, computed, onMounted, onUnmounted } from 'vue'
import api from '../../api'
import { OfficeBuilding, User, Plus, Monitor, Refresh } from '@element-plus/icons-vue'
import { useWebSocket } from '../../composables/useWebSocket'

const stats = ref({ committees: 0, staff: 0 })
const monitorData = ref({ current: null })
const scope = ref('1m')
const chartWidth = 240
const chartHeight = 48
let refreshTimer = null

// ===== 运维操作 =====
const forceReloading = ref(false)

async function handleForceReload() {
  try {
    await ElMessageBox.confirm(
      '将通知所有在线用户重新加载页面，正在填写的内容会丢失。确定继续？',
      '强制所有人刷新',
      { type: 'warning', confirmButtonText: '确定刷新', cancelButtonText: '取消' }
    )
  } catch (e) {
    return  // 用户取消
  }
  forceReloading.value = true
  try {
    const { data } = await api.post('/api/admin/force-reload')
    ElMessage.success(data.message || '已通知所有在线用户')
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || '操作失败')
  } finally {
    forceReloading.value = false
  }
}

// ===== 实时监控 =====
const { on: onWs, off: offWs, isConnected: wsConnected } = useWebSocket()
const realtimeSeries = ref([])      // [{ t, cpu, mem }]
const realtimeInterval = ref(2)     // 推送间隔（秒），由后端下发
const REALTIME_POINTS = 60          // 图表保留点数：60 × 2s = 2 分钟

function handleSystemMetrics(msg) {
  const s = msg?.data
  if (!s) return
  if (msg.interval) realtimeInterval.value = msg.interval
  monitorData.value = { ...monitorData.value, current: s }

  const next = realtimeSeries.value.concat({
    t: s.timestamp ?? Date.now() / 1000,
    cpu: s.cpu_percent ?? 0,
    mem: s.mem_percent ?? 0
  })
  realtimeSeries.value = next.length > REALTIME_POINTS ? next.slice(-REALTIME_POINTS) : next
}

async function startRealtime() {
  onWs('system_metrics', handleSystemMetrics)
  try {
    const res = await api.get('/api/system/monitor/realtime')
    if (res.data?.interval) realtimeInterval.value = res.data.interval
    if (res.data?.current) monitorData.value = { current: res.data.current }
    const series = (res.data?.series || []).map(s => ({
      t: s.timestamp,
      cpu: s.cpu_percent ?? 0,
      mem: s.mem_percent ?? 0
    }))
    realtimeSeries.value = series.length > REALTIME_POINTS ? series.slice(-REALTIME_POINTS) : series
  } catch (e) { console.error(e) }
}

function stopRealtime() {
  offWs('system_metrics', handleSystemMetrics)
  realtimeSeries.value = []
}

function handleScopeChange(val) {
  if (val === 'realtime') {
    startRealtime()
  } else {
    stopRealtime()
    fetchMonitor()
  }
}

const rtCpuData = computed(() => realtimeSeries.value.map(p => [p.t, p.cpu]))
const rtMemData = computed(() => realtimeSeries.value.map(p => [p.t, p.mem]))
const rtCpuPath = computed(() => buildPath(rtCpuData.value))
const rtMemPath = computed(() => buildPath(rtMemData.value))
const rtCpuAreaPath = computed(() => buildAreaPath(rtCpuData.value))
const rtMemAreaPath = computed(() => buildAreaPath(rtMemData.value))

const chartData = computed(() => {
  const cpu = monitorData.value.cpu || []
  const mem = monitorData.value.mem || []
  return { cpu, mem }
})

function buildPath(data, smooth = true) {
  if (!data.length) return ''
  const w = chartWidth
  const h = chartHeight
  const values = data.map(d => d[1])
  const min = Math.min(...values)
  const max = Math.max(...values)
  const range = max - min || 1
  const pad = 4
  const points = data.map((d, i) => {
    const x = (i / (data.length - 1 || 1)) * w
    const y = h - pad - ((d[1] - min) / range) * (h - pad * 2)
    return [x, y]
  })
  if (points.length < 2) return ''
  // 简单折线
  return points.map((p, i) => (i === 0 ? `M${p[0]},${p[1]}` : `L${p[0]},${p[1]}`)).join(' ')
}

function buildAreaPath(data) {
  if (!data.length) return ''
  const path = buildPath(data)
  const last = data[data.length - 1]
  const first = data[0]
  if (!last || !first) return ''
  const w = chartWidth
  const h = chartHeight
  const lastIdx = (data.length - 1) / (data.length - 1 || 1) * w
  return `${path} L${lastIdx},${h} L0,${h} Z`
}

const cpuPath = computed(() => buildPath(chartData.value.cpu))
const cpuAreaPath = computed(() => buildAreaPath(chartData.value.cpu))
const memPath = computed(() => buildPath(chartData.value.mem))
const memAreaPath = computed(() => buildAreaPath(chartData.value.mem))

function cpuColor() {
  const v = monitorData.value.current?.cpu_percent ?? 0
  if (v > 85) return '#f56c6c'
  if (v > 65) return '#e6a23c'
  return '#67c23a'
}
function memColor() {
  const v = monitorData.value.current?.mem_percent ?? 0
  if (v > 85) return '#f56c6c'
  if (v > 65) return '#e6a23c'
  return '#67c23a'
}
function diskColor() {
  const v = monitorData.value.current?.disk_percent ?? 0
  if (v > 85) return '#f56c6c'
  if (v > 65) return '#e6a23c'
  return '#67c23a'
}
const cpuGradient = computed(() => `linear-gradient(90deg, ${cpuColor()}88, ${cpuColor()})`)
const memGradient = computed(() => `linear-gradient(90deg, ${memColor()}88, ${memColor()})`)
const diskGradient = computed(() => `linear-gradient(90deg, ${diskColor()}88, ${diskColor()})`)

function formatBytes(bytes) {
  if (!bytes) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let val = bytes
  while (val >= 1024 && i < units.length - 1) { val /= 1024; i++ }
  return `${val.toFixed(i > 0 ? 1 : 0)} ${units[i]}`
}

const backupWarning = ref('')
async function fetchStatus() {
  try {
    const { data } = await api.get('/api/system/status')
    backupWarning.value = data.last_error ? '自动快照失败，请检查磁盘和附件。最近成功时间 ' +
      (data.last_save ? new Date(data.last_save).toLocaleString() : '暂无') :
      (data.auto_save_enabled ? '' : '自动保存未运行')
  } catch {
    backupWarning.value = '无法获取自动保存状态'
  }
}
async function fetchMonitor() {
  fetchStatus()
  if (scope.value === 'realtime') return  // 实时模式由 WebSocket 推送驱动
  try {
    const res = await api.get(`/api/system/monitor?scope=${scope.value}`)
    monitorData.value = res.data
  } catch (e) { console.error(e) }
}

onMounted(async () => {
  refreshTimer = setInterval(fetchMonitor, 30000)
  try {
    const [cRes, sRes] = await Promise.all([
      api.get('/api/admin/committees'),
      api.get('/api/admin/staff')
    ])
    stats.value.committees = cRes.data.length
    stats.value.staff = sRes.data.length
  } catch (e) { console.error(e) }
  fetchMonitor()
})

onUnmounted(() => {
  if (refreshTimer) clearInterval(refreshTimer)
  offWs('system_metrics', handleSystemMetrics)
})
</script>

<style scoped>
.home-page { max-width: 900px; margin: 0 auto; }

.stat-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; margin-bottom: 24px; }
.stat-card {
  background: #fff; border-radius: 14px; padding: 24px;
  display: flex; align-items: center; gap: 20px;
  box-shadow: 0 1px 3px rgba(0,0,0,0.06); cursor: pointer;
  transition: all 0.25s ease;
}
.stat-card:hover { box-shadow: 0 4px 16px rgba(0,0,0,0.1); transform: translateY(-2px); }
.stat-icon {
  width: 52px; height: 52px; border-radius: 14px;
  display: flex; align-items: center; justify-content: center;
  color: #fff; flex-shrink: 0;
}
.stat-body { flex: 1; }
.stat-value { font-size: 32px; font-weight: 700; color: #0f172a; line-height: 1.2; }
.stat-label { font-size: 14px; color: #64748b; margin-top: 2px; }

/* ===== 监控看板 ===== */
.monitor-card { margin-bottom: 24px; }

.ops-card { margin-bottom: 24px; }
.ops-row { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.ops-info { flex: 1; }
.ops-name { font-size: 14px; font-weight: 600; color: #0f172a; }
.ops-desc { font-size: 12px; color: #64748b; margin-top: 4px; line-height: 1.6; }
.card-header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
.card-title {
  display: flex; align-items: center; gap: 8px;
  font-size: 16px; font-weight: 600; color: #0f172a;
}
.card-title .el-icon { color: var(--brand-primary); font-size: 20px; }
.monitor-controls { display: flex; align-items: center; gap: 8px; }

.monitor-grid { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 20px; }

/* 仪表卡片 */
.gauge-card {
  background: #f8fafc; border-radius: 12px; padding: 16px;
  border: 1px solid #eef2f6;
}
.gauge-header {
  display: flex; justify-content: space-between; align-items: center;
  margin-bottom: 10px;
}
.gauge-label { font-size: 13px; font-weight: 600; color: #64748b; text-transform: uppercase; letter-spacing: 0.5px; }
.gauge-value { font-size: 24px; font-weight: 800; line-height: 1; }

/* 进度条 */
.gauge-bar { margin-bottom: 8px; }
.gauge-track {
  height: 8px; background: #e2e8f0; border-radius: 4px; overflow: hidden;
}
.gauge-fill { height: 100%; border-radius: 4px; transition: width 0.6s ease; }

/* 内存/磁盘详情 */
.mem-detail { font-size: 12px; color: #94a3b8; margin-top: 6px; }
.mem-divider { margin: 0 4px; color: #cbd5e1; }
.mem-hint { color: #cbd5e1; font-style: italic; }

/* 折线图 */
.sparkline { margin-top: 10px; height: 48px; }
.sparkline-svg { width: 100%; height: 100%; }

/* ===== 实时监控 ===== */
.live-badge {
  display: inline-flex; align-items: center; gap: 6px;
  font-size: 12px; font-weight: 600; color: #16a34a;
  background: rgba(22, 163, 74, 0.1);
  padding: 3px 10px; border-radius: 999px;
}
.live-badge.offline { color: #e6a23c; background: rgba(230, 162, 60, 0.12); }
.live-dot {
  width: 7px; height: 7px; border-radius: 50%;
  background: currentColor;
  animation: live-pulse 1.4s ease-in-out infinite;
}
.live-badge.offline .live-dot { animation: none; }
@keyframes live-pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.35; transform: scale(0.75); }
}

.realtime-panel {
  margin-top: 20px; padding: 16px;
  background: #f8fafc; border-radius: 12px; border: 1px solid #eef2f6;
}
.realtime-header {
  display: flex; justify-content: space-between; align-items: center;
  flex-wrap: wrap; gap: 8px; margin-bottom: 10px;
}
.realtime-title { font-size: 13px; font-weight: 600; color: #475569; }
.realtime-meta { font-size: 12px; color: #94a3b8; }
.realtime-chart { height: 90px; }
.realtime-legend { display: flex; gap: 16px; margin-top: 10px; font-size: 12px; color: #64748b; }
.realtime-legend span { display: inline-flex; align-items: center; gap: 6px; }
.legend-dot { width: 8px; height: 8px; border-radius: 2px; display: inline-block; }

/* 快捷操作 */
.card-header:last-of-type { margin-bottom: 0; }
.quick-card { margin-top: 0; }
.quick-actions { display: flex; gap: 12px; }
</style>
