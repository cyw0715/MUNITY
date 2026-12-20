import { ref, onMounted, onUnmounted } from 'vue'
import api from '../api'

// 通知状态
const notifications = ref({
  directives: false,
  documents: false,
  updates: false,
  meetingFiles: false,
  messages: false,
  endorsements: false
})

// 上次检查的数量
const lastCounts = ref({
  directives: 0,
  documents: 0,
  updates: 0,
  meetingFiles: 0,
  messages: 0,
  endorsements: 0
})

let pollTimer = null
let initialized = false

let session = 0
export function resetNotifications() {
  session++
  clearInterval(pollTimer)
  pollTimer = null
  initialized = false
  for (const key of Object.keys(lastCounts.value)) {
    lastCounts.value[key] = 0
    notifications.value[key] = false
  }
}

export function useNotification(role) {
  const id = JSON.parse(localStorage.getItem('user') || 'null')?.id
  const storageKey = 'notification_counts_' + role + '_' + id
  // 从 localStorage 恢复上次的数量
  function restoreCounts() {
    const saved = localStorage.getItem(storageKey)
    if (saved) {
      try {
        lastCounts.value = JSON.parse(saved)
      } catch (e) {}
    }
  }

  // 保存数量到 localStorage
  function saveCounts() {
    localStorage.setItem(storageKey, JSON.stringify(lastCounts.value))
  }

  // 检查新内容
  async function checkNewItems() {
    const account = session
    try {
      if (role === 'staff') {
        const [dRes, docRes, uRes] = await Promise.all([
          api.get('/api/staff/directives').catch(() => ({ data: [] })),
          api.get('/api/staff/documents'),
          api.get('/api/staff/updates').catch(() => ({ data: [] }))
        ])
        if (account !== session) return

        const newDirectives = dRes.data.length
        const newDocuments = docRes.data.length
        const newUpdates = uRes.data.filter(u => u.type === 'text').length

        // 只在初始化后才比较（避免首次加载就闪动）
        // 使用 || 保证 WS 触发的通知不会被轮询覆盖
        if (initialized) {
          notifications.value.directives = notifications.value.directives || (newDirectives > lastCounts.value.directives)
          notifications.value.documents = notifications.value.documents || (newDocuments > lastCounts.value.documents)
          notifications.value.updates = notifications.value.updates || (newUpdates > lastCounts.value.updates)
        }

        lastCounts.value.directives = newDirectives
        lastCounts.value.documents = newDocuments
        lastCounts.value.updates = newUpdates
        saveCounts()
      } else if (role === 'delegate') {
        const [uRes, mRes, msgRes, endRes] = await Promise.all([
          api.get('/api/delegate/updates').catch(() => ({ data: [] })),
          api.get('/api/delegate/meeting-files').catch(() => ({ data: [] })),
          api.get('/api/delegate/async-messages/unread-count').catch(() => ({ data: { count: 0 } })),
          api.get('/api/delegate/endorsements').catch(() => ({ data: [] }))
        ])
        if (account !== session) return

        const newUpdates = uRes.data.filter(u => u.type === 'text').length
        const newMeetingFiles = mRes.data.length
        const newMessages = msgRes.data.count || 0
        const newEndorsements = Array.isArray(endRes.data) ? endRes.data.length : 0
        // 只在初始化后才比较（避免首次加载就闪动）
        // 使用 || 保证 WS 触发的通知不会被轮询覆盖
        if (initialized) {
          notifications.value.updates = notifications.value.updates || (newUpdates > lastCounts.value.updates)
          notifications.value.meetingFiles = notifications.value.meetingFiles || (newMeetingFiles > lastCounts.value.meetingFiles)
          notifications.value.messages = notifications.value.messages || (newMessages > lastCounts.value.messages)
          notifications.value.endorsements = notifications.value.endorsements || (newEndorsements > lastCounts.value.endorsements)
        }

        lastCounts.value.updates = newUpdates
        lastCounts.value.meetingFiles = newMeetingFiles
        lastCounts.value.messages = newMessages
        lastCounts.value.endorsements = newEndorsements
        saveCounts()
      }

      if (!initialized) {
        initialized = true
      }
    } catch (e) {}
  }

  // 清除某个通知（用户点击后）
  function clearNotification(type) {
    notifications.value[type] = false
  }

  // 启动轮询
  function startPolling() {
    stopPolling()
    restoreCounts()
    checkNewItems()
    pollTimer = setInterval(checkNewItems, 10000) // 每10秒检查一次
  }

  // 停止轮询
  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }

  return {
    notifications,
    clearNotification,
    startPolling,
    stopPolling
  }
}
