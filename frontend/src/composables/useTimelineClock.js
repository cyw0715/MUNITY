import { onUnmounted, ref } from 'vue'

export function useTimelineClock() {
  const timeline = ref(null)
  let offset = 0
  function sync(value) {
    offset = Date.parse(value?.server_time) - Date.now()
    timeline.value = value
  }
  const timer = setInterval(() => {
    const data = timeline.value
    if (!data?.conference_date || !Number.isFinite(offset)) return
    const elapsed = Date.now() + offset - Date.parse(data.last_updated)
    const days = Math.floor(elapsed * data.days_per_hour / 3600000)
    if (!Number.isFinite(days)) return
    const time = Date.parse(data.conference_date) + days * 86400000
    data.current_date = new Date(time).toISOString().slice(0, 10)
  }, 1000)
  onUnmounted(() => clearInterval(timer))
  return { timeline, sync }
}
