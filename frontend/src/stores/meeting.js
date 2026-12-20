import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'
import { useWebSocket } from '../composables/useWebSocket'

/**
 * 全局会议状态 Store
 * 生命周期 = SPA 生命周期，不受路由切换影响
 * 
 * 计时器架构：服务端持久化作为基准时钟
 * - 状态变化时提交版本，服务端按基准时间推算并广播。各终端本地刷新显示。
 */
export const useMeetingStore = defineStore('meeting', () => {
  // ============ 状态 ============

  const currentAgenda = ref(null)
  const agendaItems = ref([])
  const activeMotion = ref(null)
  const speakersList = ref([])
  const currentSpeaker = ref(null)

  // 主发言名单：本会场启用该功能、且当前没有活跃动议时，
  // speakersList 装载的是主发言名单。它只跑单位时长计时（没有总时长），
  // 时长按会场保存，可在计时器抬头栏直接调整。
  const mainSpeakersEnabled = ref(false)
  const mainUnitDuration = ref(60)
  const isMainSpeakerMode = computed(() => mainSpeakersEnabled.value && !activeMotion.value)

  // 计时器（由服务端状态驱动）
  const timerRunning = ref(false)
  const unitRemaining = ref(0)
  const totalRemaining = ref(0)
  const elapsedSeconds = ref(0)

  // 本地时钟
  let interval = null
  let mainRun
  let isControlling = false
  let version
  let epoch = 0
  let lastTick = 0
  let timerQueue = Promise.resolve()
  let sequence = 0
  let session = 0
  const drafts = new Map()

  // 发言记录
  const speechContent = ref('')

  // 基础数据
  const delegations = ref([])
  const allDelegates = ref([])

  // ============ 计算属性 ============

  const hasActiveMeeting = computed(() => !!activeMotion.value)
  const isSpeaking = computed(() => !!currentSpeaker.value)
  
  const formattedUnitTime = computed(() => formatTime(unitRemaining.value))
  const formattedTotalTime = computed(() => formatTime(totalRemaining.value))

  // ============ 计时器核心 ============

  function formatTime(seconds) {
    if (seconds < 0) seconds = 0
    const m = Math.floor(seconds / 60)
    const s = seconds % 60
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
  }

  function tickDown() {
    const delta = Math.floor((Date.now() - lastTick) / 1000)
    if (delta <= 0) return
    lastTick += delta * 1000
    const unit = isMainSpeakerMode.value || (currentSpeaker.value && activeMotion.value?.unit_duration)
    const total = !!activeMotion.value?.total_duration
    const step = Math.min(delta, unit ? unitRemaining.value : Infinity, total ? totalRemaining.value : Infinity)
    elapsedSeconds.value += step
    totalRemaining.value = Math.max(0, totalRemaining.value - step)
    unitRemaining.value = Math.max(0, unitRemaining.value - step)
    if ((unit && !unitRemaining.value) || (total && !totalRemaining.value)) {
      const push = isControlling
      stopAllTicks()
      if (push) pushTimerState()
      ElMessage.warning(total && !totalRemaining.value ? '总时长已耗尽！' : '单位发言时间到！')
    }
  }

  function stopAllTicks() {
    clearInterval(interval)
    interval = null
    timerRunning.value = false
    isControlling = false
  }

  function startTicks(controller) {
    stopAllTicks()
    timerRunning.value = true
    isControlling = controller
    lastTick = Date.now()
    interval = setInterval(tickDown, 1000)
  }

  function applyTimerSync(timer, refresh = false) {
    if (timer.version < version || (!refresh && timer.version === version && version !== undefined)) return
    version = timer.version
    stopAllTicks()
    unitRemaining.value = timer.unit_remaining
    totalRemaining.value = timer.total_remaining
    elapsedSeconds.value = timer.elapsed || 0
    if (timer.running) startTicks(false)
  }

  async function loadTimerState() {
    const id = activeMotion.value?.id
    const token = epoch
    if (!id) return
    try {
      const { data } = await api.get('/api/staff/motions/' + id + '/timer-state')
      if (epoch === token && activeMotion.value?.id === id) applyTimerSync(data, true)
    } catch {
      if (epoch === token) ElMessage.error('计时状态加载失败，请刷新')
    }
  }

  function pushTimerState() {
    const id = activeMotion.value?.id
    if (!id) return
    const token = epoch
    const state = {
      running: timerRunning.value, unit_remaining: unitRemaining.value,
      total_remaining: totalRemaining.value, elapsed: elapsedSeconds.value
    }
    const expected = version
    if (version !== undefined) version++
    timerQueue = timerQueue.then(async () => {
      if (token !== epoch || id !== activeMotion.value?.id) return
      try {
        const response = await api.put('/api/staff/motions/' + id + '/timer-sync', { ...state, version: expected })
        if (token === epoch && version === undefined) version = response?.data?.version
      } catch {
        if (token !== epoch) return
        epoch++
        version = undefined
        stopAllTicks()
        ElMessage.warning('计时状态已变化，正在重新同步')
        await loadTimerState()
      }
    })
    return timerQueue
  }

  function startLocalTick() {
    if (!activeMotion.value && !currentSpeaker.value) return
    if (activeMotion.value?.total_duration && !totalRemaining.value) return
    if ((isMainSpeakerMode.value || (currentSpeaker.value && activeMotion.value?.unit_duration)) && !unitRemaining.value) return
    startTicks(true)
    return pushTimerState()
  }

  function stopLocalTick() {
    if (timerRunning.value) tickDown()
    stopAllTicks()
    return pushTimerState()
  }

  // ============ WebSocket 监听 ============

  let wsCleanup = null

  function registerWebSocketListener() {
    if (wsCleanup) return
    const ws = useWebSocket()
    const handler = (data) => {
      applyMeetingUpdate(data)
    }
    ws.on('*', handler)
    wsCleanup = () => ws.off('*', handler)
  }

  function unregisterWebSocketListener() {
    if (wsCleanup) {
      wsCleanup()
      wsCleanup = null
    }
  }

  // ============ 数据加载 ============

  let fullStateInFlight = null
  let refreshPending = false
  async function loadFullState() {
    if (fullStateInFlight) {
      refreshPending = true
      return fullStateInFlight
    }
    const account = session
    fullStateInFlight = (async () => {
      try {
        const [agendaRes, motionRes, delRes] = await Promise.all([
          api.get('/api/staff/agenda').catch(e => {
            if (e.response?.status === 403) return { data: [] }
            throw e
          }),
          api.get('/api/staff/motions'),
          api.get('/api/staff/delegations'),
        ])
        if (account !== session) return
        agendaItems.value = agendaRes.data
        currentAgenda.value = agendaRes.data.find(a => a.is_active) || null

        const active = motionRes.data.find(m => m.status === 'active')
        delegations.value = delRes.data
        if (active?.id !== activeMotion.value?.id) {
          epoch++
          version = undefined
          stopAllTicks()
          showSpeaker(null)
          speakersList.value = []
        }
        if (active) {
          activeMotion.value = active
          // 不从 motion 配置重置计时器 — 从服务端恢复
          await loadTimerState()
          await loadSpeakers()
        } else {
          activeMotion.value = null
          // 没有活跃动议时显示主发言名单（未启用该功能时这里会置空）
          await loadMainSpeakers()
        }
      } catch (e) {
        if (account === session) ElMessage.error('加载会议状态失败')
      }
    })()
    try {
      await fullStateInFlight
    } finally {
      if (account === session) {
        fullStateInFlight = null
        if (refreshPending) {
          refreshPending = false
          await loadFullState()
        }
      }
    }
  }

  function speakerKey(speaker) {
    return (activeMotion.value?.id ?? 'main') + '/' + speaker.id
  }

  function showSpeaker(next) {
    const old = currentSpeaker.value
    if (old && speechContent.value !== (old.content || '')) drafts.set(speakerKey(old), speechContent.value)
    currentSpeaker.value = next
    speechContent.value = next ? drafts.get(speakerKey(next)) ?? next.content ?? '' : ''
  }

  async function loadSpeakers() {
    const id = activeMotion.value?.id
    if (!id) return
    const request = ++sequence
    try {
      const { data } = await api.get('/api/staff/motions/' + id + '/speakers')
      if (request !== sequence || id !== activeMotion.value?.id) return
      speakersList.value = data.sort((a, b) => a.order - b.order)
      const selected = data.find(s => s.is_current) ??
        data.find(s => s.is_current === undefined && s.id === currentSpeaker.value?.id && !s.has_spoken)
      showSpeaker(selected || null)
    } catch { ElMessage.warning('发言名单同步失败') }
  }

  async function loadMainSpeakers() {
    const request = ++sequence
    try {
      const { data } = await api.get('/api/staff/main-speakers')
      if (request !== sequence || activeMotion.value) return
      mainSpeakersEnabled.value = true
      speakersList.value = data
      const next = data.find(s => s.id === currentSpeaker.value?.id)
      if (!next) stopAllTicks()
      showSpeaker(next || null)
      await loadMainUnitDuration()
    } catch (e) {
      if (request !== sequence || activeMotion.value) return
      if (e.response?.status !== 403) return ElMessage.warning('主发言名单同步失败')
      mainSpeakersEnabled.value = false
      speakersList.value = []
      stopAllTicks()
      showSpeaker(null)
    }
  }

  async function loadMainUnitDuration() {
    const account = session
    try {
      const { data } = await api.get('/api/staff/main-speakers/unit-duration')
      if (account !== session) return
      mainUnitDuration.value = data.unit_duration || 60
      // 待机状态下表盘要反映设定时长，否则停在残留的 00:00
      if (isMainSpeakerMode.value && !timerRunning.value && !currentSpeaker.value) {
        unitRemaining.value = mainUnitDuration.value
        elapsedSeconds.value = 0
      }
    } catch (e) {}
  }

  /** 调整主发言名单的单位时长（秒）；未在计时时同步表盘 */
  async function setMainUnitDuration(seconds) {
    const value = Math.max(5, Math.min(3600, Math.round(Number(seconds) || 60)))
    mainUnitDuration.value = value
    try {
      await api.put('/api/staff/main-speakers/unit-duration', { unit_duration: value })
    } catch (e) {
      ElMessage.error(e.response?.data?.detail || '设置时长失败')
      return
    }
    if (isMainSpeakerMode.value && !timerRunning.value) {
      unitRemaining.value = value
      elapsedSeconds.value = 0
    }
  }

  /** 按当前模式重新拉取名单位：主发言名单 / 动议发言名单 */
  async function refreshSpeakers() {
    if (isMainSpeakerMode.value) await loadMainSpeakers()
    else await loadSpeakers()
  }

  async function loadDelegates() {
    if (!allDelegates.value.length) {
      try {
        const account = session
        const { data } = await api.get('/api/staff/delegates')
        if (account !== session) return
        allDelegates.value = data
      } catch (e) {}
    }
  }

  // ============ 动议操作 ============

  async function createMotion(motionData) {
    try {
      await api.post('/api/staff/motions', motionData)
      ElMessage.success('动议创建成功')
      await loadFullState()
      return true
    } catch (e) {
      ElMessage.error('创建失败')
      return false
    }
  }

  async function endMotion() {
    if (!activeMotion.value) return
    if (currentSpeaker.value && !(await saveSpeechContent())) return false
    try {
      await api.put(`/api/staff/motions/${activeMotion.value.id}/status?status=ended`)
      ElMessage.success('动议已结束')
      stopAllTicks()
      showSpeaker(null)
      activeMotion.value = null
      epoch++
      version = undefined
      unitRemaining.value = 0
      totalRemaining.value = 0
      elapsedSeconds.value = 0
      timerRunning.value = false
      // 动议结束后自动从（动议的）发言名单切换为主发言名单
      await loadMainSpeakers()
      return true
    } catch (e) {
      ElMessage.error('操作失败')
      return false
    }
  }

  // ============ 发言操作 ============

  let changing = false

  async function selectSpeaker(speaker) {
    if (changing || (!activeMotion.value && !isMainSpeakerMode.value)) return
    const token = epoch
    changing = true
    try {
      if (currentSpeaker.value && speechContent.value !== (currentSpeaker.value.content || '') && !(await saveSpeechContent())) return
      if (token !== epoch) return
      const id = activeMotion.value?.id
      const response = id ? await api.put('/api/staff/motions/' + id + '/speakers/' + speaker.id + '/start') : null
      if (token !== epoch) return
      sequence++
      stopAllTicks()
      showSpeaker(speaker)
      unitRemaining.value = id ? activeMotion.value.unit_duration : mainUnitDuration.value
      elapsedSeconds.value = 0
      if (!id) {
        mainRun = undefined
        totalRemaining.value = 0
      }
      else {
        if (response?.data?.timer) applyTimerSync(response.data.timer, true)
        await loadSpeakers()
      }
    } catch { ElMessage.error('切换发言人失败') }
    finally { changing = false }
  }

  let saves = Promise.resolve()
  function saveSpeechContent() {
    const speaker = currentSpeaker.value
    if (!speaker) return false
    const account = session
    const key = speakerKey(speaker)
    const content = speechContent.value
    const path = activeMotion.value ? 'motions/' + activeMotion.value.id + '/speakers/' : 'main-speakers/'
    drafts.set(key, content)
    saves = saves.then(async () => {
      if (session !== account) return false
      try {
        await api.put('/api/staff/' + path + speaker.id + '/content', { content })
        if (session !== account) return false
        speaker.content = content
        if (drafts.get(key) === content) drafts.delete(key)
        return true
      } catch {
        ElMessage.error('笔记保存失败，已保留草稿')
        return false
      }
    })
    return saves
  }

  async function endSpeaker() {
    if (!currentSpeaker.value || changing) return
    const key = speakerKey(currentSpeaker.value)
    const token = epoch
    changing = true
    try {
      stopAllTicks()
      if (activeMotion.value) await pushTimerState()
      if (token !== epoch || !currentSpeaker.value || key !== speakerKey(currentSpeaker.value)) return
      if (!(await saveSpeechContent())) return
      if (token !== epoch || !currentSpeaker.value || key !== speakerKey(currentSpeaker.value)) return
      if (activeMotion.value) {
        await api.put('/api/staff/motions/' + activeMotion.value.id + '/speakers/' + currentSpeaker.value.id + '/end?duration=' + elapsedSeconds.value)
        if (token !== epoch) return
        await loadSpeakers()
        if (currentSpeaker.value) return
      } else {
        mainRun ??= crypto.randomUUID()
        await api.put('/api/staff/main-speakers/' + currentSpeaker.value.id + '/end', {
          run: mainRun, duration: elapsedSeconds.value
        })
        if (token !== epoch || !currentSpeaker.value || key !== speakerKey(currentSpeaker.value)) return
        showSpeaker(null)
      }
      elapsedSeconds.value = 0
      unitRemaining.value = activeMotion.value?.unit_duration ?? mainUnitDuration.value
      if (activeMotion.value) await loadTimerState()
    } catch { ElMessage.error('结束发言失败') }
    finally { changing = false }
  }

  async function addSpeaker(delegationId, delegateId) {
    const mainMode = isMainSpeakerMode.value
    if (!mainMode && !activeMotion.value) return
    const url = mainMode
      ? '/api/staff/main-speakers'
      : `/api/staff/motions/${activeMotion.value.id}/speakers`
    try {
      await api.post(url, { delegation_id: delegationId, delegate_id: delegateId })
      await refreshSpeakers()
      return true
    } catch (e) {
      ElMessage.error(e.response?.data?.detail || '添加失败')
      return false
    }
  }

  async function removeSpeaker(speakerId) {
    const mainMode = isMainSpeakerMode.value
    if (!mainMode && !activeMotion.value) return
    const url = mainMode
      ? `/api/staff/main-speakers/${speakerId}`
      : `/api/staff/motions/${activeMotion.value.id}/speakers/${speakerId}`
    try {
      await api.delete(url)
      await refreshSpeakers()
    } catch (e) {
      ElMessage.error(e.response?.data?.detail || '操作失败')
    }
  }

  /** 拖拽排序：按当前模式提交到对应接口 */
  async function reorderSpeakers() {
    const ids = speakersList.value.map(s => s.id)
    const mainMode = isMainSpeakerMode.value
    if (!ids.length || (!mainMode && !activeMotion.value)) return
    const url = mainMode
      ? '/api/staff/main-speakers/reorder'
      : `/api/staff/motions/${activeMotion.value.id}/speakers/reorder`
    try {
      await api.put(url, { speaker_ids: ids })
    } catch (e) {}
  }

  // ============ 议程操作 ============

  async function activateAgenda(itemId) {
    try {
      await api.put(`/api/staff/agenda/${itemId}/activate`)
      await loadFullState()
      return true
    } catch (e) {
      ElMessage.error('操作失败')
      return false
    }
  }

  // ============ WebSocket 同步 ============

  function applyMeetingUpdate(data) {
    if (activeMotion.value?.committee_id && data.committee_id && data.committee_id !== activeMotion.value.committee_id) return
    switch (data.type) {
      case 'timer_sync':
        if (data.motion_id === activeMotion.value?.id) {
          applyTimerSync(data.timer)
        }
        break
      case 'motion_changed':
        loadFullState()
        break
      case 'speaker_changed':
        loadSpeakers()
        break
      case 'speakers_updated':
        if (data.motion_id && data.motion_id !== activeMotion.value?.id) break
        if (data.timer) applyTimerSync(data.timer)
        else if (data.action === 'ended' || data.action === 'removed') loadTimerState()
        loadSpeakers()
        break
      case 'main_speakers_updated':
        if (isMainSpeakerMode.value) loadMainSpeakers()
        break
      case 'agenda_changed':
        currentAgenda.value = data.agenda || agendaItems.value.find(a => a.id === data.item_id) || null
        if (!currentAgenda.value || data.action !== 'activated') loadFullState()
        else agendaItems.value.forEach(a => { a.is_active = a.id === currentAgenda.value.id })
        break
    }
  }

  // ============ 清理 ============

  function cleanup() {
    stopAllTicks()
    unregisterWebSocketListener()
    epoch++
    sequence++
    session++
    refreshPending = false
    fullStateInFlight = null
    version = undefined
    currentAgenda.value = activeMotion.value = currentSpeaker.value = null
    for (const list of [agendaItems, speakersList, delegations, allDelegates]) list.value = []
    mainSpeakersEnabled.value = false
    mainUnitDuration.value = 60
    elapsedSeconds.value = totalRemaining.value = unitRemaining.value = 0
    speechContent.value = ''
    drafts.clear()
  }

  return {
    currentAgenda, agendaItems,
    activeMotion, speakersList, currentSpeaker,
    timerRunning, unitRemaining, totalRemaining, elapsedSeconds,
    isControlling,
    speechContent, delegations, allDelegates,
    hasActiveMeeting, isSpeaking, formattedUnitTime, formattedTotalTime,
    loadFullState, loadSpeakers, loadDelegates,
    loadTimerState,
    startLocalTick, stopLocalTick, pushTimerState,
    createMotion, endMotion,
    selectSpeaker, saveSpeechContent, endSpeaker,
    addSpeaker, removeSpeaker, reorderSpeakers,
    mainSpeakersEnabled, isMainSpeakerMode, loadMainSpeakers, refreshSpeakers,
    mainUnitDuration, loadMainUnitDuration, setMainUnitDuration,
    activateAgenda,
    registerWebSocketListener, unregisterWebSocketListener,
    applyMeetingUpdate,
    cleanup
  }
})
