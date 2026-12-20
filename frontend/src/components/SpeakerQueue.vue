<template>
  <div class="queue">
    <div v-if="room" class="budget" :class="{ warn: room.short > 0 }" aria-live="polite">
      <strong>总剩余 {{ store.formattedTotalTime }}</strong>
      <span>待发言 {{ waiting.length }} 人 · 还可加 {{ room.extra }} 人</span>
      <span v-if="room.short">按完整时长超出 {{ room.short }} 秒，{{ room.overflow ? room.overflow + ' 人可能讲不完' : '当前发言时间不足' }}</span>
      <small v-else>{{ store.currentSpeaker ? '扣除当前剩余时长后，' : '' }}最多容纳 {{ room.slots }} 个完整发言</small>
    </div>
    <form class="search" @submit.prevent="byName">
      <el-input v-model="term" placeholder="团名 / 拼音首字母 / 缩写 / 席位" clearable aria-label="搜索发言人" />
      <el-button native-type="submit" type="primary" :disabled="loading || !data.committee_id" :loading="busy">加入</el-button>
    </form>
    <div class="tools">
      <el-checkbox v-model="present">仅出席</el-checkbox>
      <el-checkbox v-model="individual">按席位</el-checkbox>
      <el-button text type="primary" @click="multi = !multi; picked = []">{{ multi ? '取消多选' : '批量选择' }}</el-button>
      <el-button text :disabled="loading || busy" @click="load">刷新</el-button>
    </div>
    <div class="choices">
      <button v-for="c in visible" :key="c.key" :disabled="busy" :class="{ picked: picked.includes(c.key), queued: c.count }"
        :aria-pressed="multi && picked.includes(c.key)" @click="choose(c)">
        {{ c.label }} <small v-if="c.count">在列 ×{{ c.count }}</small>
      </button>
      <span v-if="!visible.length">{{ loading ? '加载中…' : '没有匹配项' }}</span>
    </div>
    <div v-if="multi" class="tools">
      <el-button size="small" @click="picked = visible.filter(c => !c.count).map(c => c.key)">全选未在列</el-button>
      <el-button size="small" type="primary" :disabled="!picked.length" :loading="busy" @click="commit(picked.map(k => choices.find(c => c.key === k)))">按顺序加入 {{ picked.length }} 项</el-button>
    </div>
    <small v-else>点击即加入，也可用逗号分隔连续输入。拖动下方手柄调整顺序。</small>
  </div>
</template>
<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { ElButton, ElInput, ElCheckbox, ElMessage, ElMessageBox } from 'element-plus'
import { useMeetingStore } from '../stores/meeting'
import { capacity, resolveNames, tokens } from '../utils/queue'
import api from '../api'

const store = useMeetingStore()
const term = ref(''), picked = ref([]), data = ref({ people: [], groups: [] })
const busy = ref(false), loading = ref(true), multi = ref(false), present = ref(false), individual = ref(false)
const pending = computed(() => store.speakersList.filter(s => !s.has_spoken))
const waiting = computed(() => pending.value.filter(s => s.id !== store.currentSpeaker?.id))
const room = computed(() => store.activeMotion?.total_duration > 0
  ? capacity(store.totalRemaining, store.activeMotion.unit_duration, store.unitRemaining, store.currentSpeaker, waiting.value.length)
  : null)

async function load() {
  loading.value = true
  try { data.value = (await api.get('/api/staff/speaker-options')).data; picked.value = [] }
  catch { ElMessage.error('名单加载失败，请刷新') }
  finally { loading.value = false }
}
onMounted(load)
watch([present, individual], () => { picked.value = [] })
const choices = computed(() => {
  const list = []
  const people = data.value.people.filter(p => !present.value || p.is_present)
  for (const g of data.value.groups) {
    const members = people.filter(p => p.delegation_id === g.id)
    if (present.value && !members.length) continue
    const group = pending.value.filter(q => q.delegation_id === g.id)
    const terms = [g.name.toLowerCase(), ...tokens(g.name + ' ' + g.alias)]
    if (!individual.value) list.push({ key: 'g'+g.id, group:g.id, label:g.name, terms, count:group.length })
    for (const p of members) {
      list.push({ key:'p'+p.id, group:g.id, person:p.id, label:g.name + ' · ' + p.seat,
        terms:[...tokens([p.seat,p.username,p.alias].join(' ')), ...(individual.value ? terms : [])]
          .filter(t => individual.value || !terms.includes(t)),
        count:group.filter(q => q.delegate_id === p.id).length })
    }
  }
  return list
})
const visible = computed(() => {
  const keys = tokens(term.value)
  return choices.value.filter(c => keys.length ? keys.some(t => c.terms.some(v => v.includes(t))) : !!c.person === individual.value)
})
async function choose(c) {
  if (!multi.value) return commit([c])
  picked.value = picked.value.includes(c.key) ? picked.value.filter(k => k !== c.key) : [...picked.value,c.key]
}
function byName() {
  if (loading.value || !data.value.committee_id) return
  const {result,error} = resolveNames(term.value, choices.value)
  if (error) return ElMessage.warning(error)
  if (result.length) commit(result)
}
async function commit(rows) {
  if (busy.value || loading.value || !rows.length) return
  busy.value = true
  const motion_id = store.activeMotion?.id ?? null
  try {
    if (rows.some(c => c.count) || new Set(rows.map(c => c.key)).size !== rows.length) {
      await ElMessageBox.confirm('包含已在名单或重复的条目，仍要追加吗？', '重复确认',{confirmButtonText:'确定',cancelButtonText:'取消'})
    }
    await api.post('/api/staff/speakers/batch', { committee_id:data.value.committee_id, motion_id,
      entries: rows.map(c => ({ delegation_id:c.group, delegate_id:c.person })) })
    term.value = ''
    picked.value = []
    await store.refreshSpeakers()
    ElMessage.success('已加入 ' + rows.length + ' 项')
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error(e.response?.data?.detail || '添加失败，请刷新核对')
  } finally { busy.value = false }
}
</script>
<style scoped>
.queue { padding: 12px 16px; border-bottom: 1px solid #e2e8f0; font-size: 13px; color: #52657b; }
.budget { display:flex; flex-wrap:wrap; gap:4px 12px; padding:10px; margin-bottom:10px; background:#edfaf6; color:#09674f; border-radius:8px; }
.warn { background:#fff4e4; color:#974709; }
.search,.tools,.choices { display:flex; align-items:center; gap:8px; }
.tools,.choices { flex-wrap:wrap; }
.tools :deep(.el-checkbox),.tools :deep(.el-button) { margin:0; }
.choices { max-height:126px; overflow:auto; margin:6px 0; }
.choices button { padding:7px 10px; cursor:pointer; background:#f4f7fd; border:1px solid #dce4f0; border-radius:7px; color:#274365; }
.choices .queued { color:#1859ae; border-color:#96b8ef; }
.choices .picked,.choices button:hover { background:#285fb6; color:white; }
</style>
