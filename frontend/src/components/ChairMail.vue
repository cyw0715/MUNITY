<template>
  <details class="mail" ref="panel">
    <summary>联系主席团 · 我的来信与回复（{{ items.length }}）</summary>
    <el-input v-model="body" type="textarea" :rows="3" maxlength="4000" placeholder="仅本会场主席团可以查看你的来信" />
    <el-button type="primary" :loading="busy" :disabled="!body.trim()" @click="send">发送给主席团</el-button>
    <el-button text @click="reload">刷新回复</el-button>
    <article v-for="q in items" :key="q.id">
      <small>{{ new Date(q.created_at).toLocaleString() }}</small>
      <p>{{ q.content }}</p><strong>{{ q.response ? '主席团回复 · ' + q.response : '等待回复' }}</strong>
    </article>
  </details>
</template>
<script setup>
import { ref,onMounted,onUnmounted } from 'vue'
import { ElInput,ElButton,ElMessage } from 'element-plus'
import api from '../api'
import { useWebSocket } from '../composables/useWebSocket'
const items=ref([]),body=ref(''),busy=ref(false),panel=ref(null)
const ws=useWebSocket()
async function reload() {
  try { items.value=(await api.get('/api/delegate/inquiries')).data }
  catch { ElMessage.error('来信加载失败') }
}
async function send() {
  busy.value=true
  try {
    await api.post('/api/delegate/inquiries',{content:body.value})
    body.value=''
    await reload()
  } catch { ElMessage.error('发送失败，请重试') }
  finally { busy.value=false }
}
function answer(){ reload(); if(panel.value) panel.value.open=true }
onMounted(()=>{ reload(); ws.on('inquiry_answered',answer) })
onUnmounted(()=>ws.off('inquiry_answered',answer))
</script>
<style scoped>
.mail { background:white; border-radius:12px; padding:16px; margin-bottom:14px; color:#294769; }
summary { cursor:pointer; font-weight:600; }
.mail :deep(.el-textarea) { margin:14px 0; }
article { padding:12px 0; margin-top:10px; border-top:1px solid #e4e9ed; white-space:pre-wrap; overflow-wrap:anywhere; }
p { margin:6px 0; }
</style>
