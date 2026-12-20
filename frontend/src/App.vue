<template>
  <div class="app-wrapper">
    <router-view />
    <div class="icp-footer">
      <a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener noreferrer">
        沪ICP备2026026317号-1
      </a>
    </div>
  </div>
</template>

<script setup>
import { watch, onUnmounted } from 'vue'
import { ElNotification } from 'element-plus'
import { initGlobalWebSocket, destroyGlobalWebSocket } from './composables/useWebSocket'
import { resetNotifications } from './composables/useNotification'
import { useMeetingStore } from './stores/meeting'
import { useAuthStore } from './stores/auth'

const auth = useAuthStore()
const meeting = useMeetingStore()
function cleanup() {
  meeting.cleanup()
  resetNotifications()
  destroyGlobalWebSocket()
  ElNotification.closeAll()
}
watch(() => auth.token, token => {
  cleanup()
  if (token) initGlobalWebSocket()
}, { immediate: true, flush: 'sync' })
onUnmounted(cleanup)
</script>

<style>
body {
  margin: 0;
  padding: 0;
  font-family: var(--font-family);
  -webkit-font-smoothing: antialiased;
}
.app-wrapper {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}
.icp-footer {
  position: fixed;
  bottom: 0;
  left: 0;
  right: 0;
  text-align: center;
  padding: 4px 0;
  font-size: 11px;
  color: #909399;
  background: rgba(245, 247, 250, 0.85);
  z-index: 9999;
  pointer-events: none;
}
.icp-footer a {
  color: #909399;
  text-decoration: none;
  pointer-events: auto;
  transition: color 0.15s;
}
.icp-footer a:hover {
  color: var(--brand-primary, #5b92e5);
}
</style>
